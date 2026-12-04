"""Offline, rule-based stand-in for a model. It emits real tool calls so the whole agent loop
(routing, tool execution, locking, telemetry) can be exercised without Ollama or API keys.

It reads the workspace state the agent embeds in the system prompt and understands a few
commands: add/move/rename/delete cards, "clear done", and "set <field> to <value>".
"""
from __future__ import annotations

import asyncio
import difflib
import json
import re
import uuid
from typing import AsyncIterator

from .base import BaseModelProvider, Completion, ToolCall, stream_text

COLUMNS = {"todo": "todo", "to do": "todo", "backlog": "todo", "doing": "doing", "in progress": "doing",
           "progress": "doing", "done": "done", "finished": "done", "complete": "done"}
COL_RE = r"(to ?do|backlog|doing|in progress|progress|done|finished|complete)"


def _norm_col(text: str) -> str:
    return COLUMNS.get(text.lower().replace("todo", "to do").strip(), "todo")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24] or "card"


class MockProvider(BaseModelProvider):
    kind = "mock"

    def available(self) -> tuple[bool, str]:
        return True, ""

    async def chat_completion(self, messages, tools=None, on_progress=None) -> Completion:
        result = await self._answer(messages, tools)
        for word in re.findall(r"\S+\s*", result.content):  # written word by word, like a real model
            await stream_text(word)
            if float(self.cfg.get("latency", 0.5)):
                await asyncio.sleep(0.03)
        return result

    async def _answer(self, messages, tools) -> Completion:
        await asyncio.sleep(float(self.cfg.get("latency", 0.5)))  # make the telemetry ticker visible
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        state = _extract(system, "workspace_state")
        manifest = _extract(system, "manifest")

        if messages[-1]["role"] == "tool":
            return self._summarize(messages)

        text = next(m["content"] for m in reversed(messages) if m["role"] == "user").strip().rstrip(".!")
        calls = self._plan(text, state, manifest, {t["name"] for t in tools or []})
        if calls:
            return Completion(content=f"Planning {len(calls)} change(s) to the canvas.", tool_calls=calls,
                              provider=self.name, model=self.model)
        return Completion(content=self._help(state), provider=self.name, model=self.model)

    async def stream_chat(self, messages) -> AsyncIterator[str]:
        result = await self.chat_completion(messages)
        for word in result.content.split(" "):
            yield word + " "

    # -- intent parsing ------------------------------------------------------------------------
    def _plan(self, text: str, state: dict, manifest: dict, tool_names: set[str]) -> list[ToolCall]:
        cards = {k: v for k, v in state.items() if k.startswith("card:") and isinstance(v, dict)}
        low = text.lower()

        def call(tool: str, **args) -> ToolCall:
            return ToolCall(id=f"mock_{uuid.uuid4().hex[:8]}", name=tool, arguments=args)

        def find(title: str) -> str | None:
            titles = {k: v.get("title", "") for k, v in cards.items()}
            for k, t in titles.items():
                if title.lower() in t.lower():
                    return k
            best = difflib.get_close_matches(title.lower(), [t.lower() for t in titles.values()], n=1, cutoff=0.4)
            return next((k for k, t in titles.items() if best and t.lower() == best[0]), None)

        def order(col: str) -> int:
            return max([c.get("order", 0) for c in cards.values() if c.get("column") == col] or [0]) + 1

        if re.search(r"\bscreenshot\b|\bmy screen\b", low) and "computer" in tool_names:
            return [call("computer", action="screenshot")]

        actions = manifest.get("actions") or {}
        if "new_note" in actions:  # Notes tool
            if m := re.match(r"(?:write|add|create|make|start)(?: a)?(?: new)? note(?: called| titled| named| about)?:? "
                             r"['\"]?(.+?)['\"]?(?:,? (?:saying|that says|with|containing|:) (.+))?$", text, re.I):
                return [call("invoke_action", name="new_note", args={"title": m.group(1), "body": m.group(2) or ""})]
            if m := re.match(r"(?:append|add) ['\"]?(.+?)['\"]? to (?:the )?(?:note )?['\"]?(.+?)['\"]?$", text, re.I):
                return [call("invoke_action", name="append", args={"note": m.group(2), "text": m.group(1)})]
            if m := re.match(r"(?:search|find)(?: my)?(?: notes?)?(?: for)? ['\"]?(.+?)['\"]?$", text, re.I):
                return [call("invoke_action", name="search", args={"query": m.group(1)})]
        if "add_items" in actions:  # Checklist tool
            if re.search(r"\bclear\b.*\b(done|completed|finished)\b", low):
                return [call("invoke_action", name="clear_done", args={})]
            if m := re.search(r"\bsort\b.*?\b(priority|due|date|text|name|alphabetical)", low):
                by = {"date": "due", "name": "text", "alphabetical": "text"}.get(m.group(1), m.group(1))
                return [call("invoke_action", name="sort", args={"by": by})]
            if m := re.match(r"(?:check off|tick off|complete|finish|mark) (?:the )?['\"]?(.+?)['\"]?(?: as done| done| off)?$", text, re.I) \
                    or re.match(r"['\"]?(.+?)['\"]? is (?:done|finished|complete)$", text, re.I):
                return [call("invoke_action", name="complete", args={"item": m.group(1)})]
            if m := re.match(r"(?:add|put)(?: items?)?:? ['\"]?(.+?)['\"]?(?: to (?:the |my )?(?:list|checklist|to-?do(?: list)?))?$",
                             text, re.I):
                items = [t.strip() for t in re.split(r",| and ", m.group(1)) if t.strip()]
                return [call("invoke_action", name="add_items", args={"items": items})]
        if "set_cell" in actions:  # Table tool
            if m := re.match(r"(?:set|put|make)(?: cell)? ([A-Za-z]\d+) (?:to|=|as) ['\"]?(.+?)['\"]?$", text, re.I):
                return [call("invoke_action", name="set_cell", args={"cell": m.group(1).upper(), "value": m.group(2)})]
            if m := re.match(r"add (?:a )?(?:new )?row(?: with)?:? (.+)$", text, re.I):
                return [call("invoke_action", name="add_row", args={"values": [v.strip() for v in m.group(1).split(",")]})]
            if m := re.match(r"add (?:a )?(?:new )?column(?: called| named| for)?:? ['\"]?(.+?)['\"]?$", text, re.I):
                return [call("invoke_action", name="add_column", args={"header": m.group(1)})]
            if m := re.match(r"sort(?: the table| it)? by (?:column )?['\"]?(.+?)['\"]?"
                             r"(?:,? (desc(?:ending)?|largest first|highest first))?$", text, re.I):
                return [call("invoke_action", name="sort_by", args={"column": m.group(1), "descending": bool(m.group(2))})]
        if "add_event" in actions:  # Planner tool
            date = (r"(today|tomorrow|(?:next |this )?(?:mon|tues|wednes|thurs|fri|satur|sun)day|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}"
                    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{1,2}(?:st|nd|rd|th)?)")
            time = r"(\d{1,2}(?::\d{2})?\s*(?:am|pm)?|noon)"
            if m := re.match(r"show (?:me )?(next week|this week|the week of (.+))$", text, re.I):
                when = m.group(2) or {"next week": "in 1 week"}.get(m.group(1).lower(), "today")
                return [call("invoke_action", name="show_week", args={"date": when})]
            if re.search(r"\bwhat(?:'s| is| do i have)\b|\b(agenda|schedule) for\b", low):
                d = re.search(date, text, re.I)
                return [call("invoke_action", name="list_day", args={"date": d.group(1) if d else "today"})]
            if m := re.match(rf"(?:move|reschedule|shift|push) (?:the |my )?(.+?) to(?: (?:on )?{date})?(?: (?:at )?{time})?$", text, re.I):
                if m.group(2) or m.group(3):
                    args = {"event": m.group(1), **({"date": m.group(2)} if m.group(2) else {}), **({"start": m.group(3)} if m.group(3) else {})}
                    return [call("invoke_action", name="move_event", args=args)]
            if m := re.match(r"(?:delete|cancel|remove) (?:the |my )?(.+?)$", text, re.I):
                return [call("invoke_action", name="delete_event", args={"event": m.group(1)})]
            if m := re.match(rf"(?:add|schedule|book|put|create|plan)(?: an?)?(?: event| meeting| appointment)?(?: for| called)?:? (.+?)"
                             rf"(?: (?:on |for )?{date})?(?: (?:at|from) {time}(?:\s*(?:-|to|until)\s*{time})?)?"
                             r"(?: (?:to|in|on) (?:the |my )?(?:calendar|planner))?$", text, re.I):
                title = m.group(1).strip()
                args = {"title": title[:1].upper() + title[1:], "date": m.group(2) or "today"}
                if m.group(3):
                    args["start"] = m.group(3)
                if m.group(4):
                    args["end"] = m.group(4)
                return [call("invoke_action", name="add_event", args=args)]
        if "add_sticky" in actions:  # Whiteboard tool
            colors = r"(yellow|pink|blue|green|purple|orange)"
            if re.search(r"\b(clear|wipe|erase)\b.*\b(board|everything|whiteboard)\b", low):
                return [call("invoke_action", name="clear", args={})]
            if re.search(r"\b(arrange|tidy|organi[sz]e|line up)\b", low):
                cols = re.search(r"(\d+) columns?", low)
                return [call("invoke_action", name="arrange_grid", args={"columns": int(cols.group(1))} if cols else {})]
            if m := re.match(r"(?:connect|link|draw an arrow from) ['\"]?(.+?)['\"]? (?:to|with|and) ['\"]?(.+?)['\"]?$", text, re.I):
                return [call("invoke_action", name="connect", args={"from": m.group(1), "to": m.group(2)})]
            if m := re.match(r"(?:draw|add|make)(?: an?)?(?: (yellow|pink|blue|green|purple|orange|red|black))? (rectangle|rect|box|square|circle|ellipse|oval)"
                             r"(?: (?:labell?ed|called|saying|with) ['\"]?(.+?)['\"]?)?$", text, re.I):
                kind = "ellipse" if m.group(2).lower() in ("circle", "ellipse", "oval") else "rect"
                return [call("invoke_action", name="add_shape", args={"type": kind, "text": m.group(3) or "", "color": (m.group(1) or "purple").lower()})]
            if m := re.match(rf"(?:add|put|create|write|make)(?: an?| some)?(?: {colors})? (?:sticky notes?|stickies|sticky|notes?)"
                             r"(?: (?:saying|that says|with|for|about|called))?:? ['\"]?(.+?)['\"]?$", text, re.I):
                items = [t.strip() for t in re.split(r",|;| and ", m.group(2)) if t.strip()]
                args = {"items": items} if len(items) > 1 else {"text": items[0] if items else m.group(2)}
                return [call("invoke_action", name="add_sticky", args={**args, **({"color": m.group(1).lower()} if m.group(1) else {})})]
            if re.search(r"\bwhat(?:'s| is) on the board\b|\blist\b.*\b(notes|board|stickies)\b", low):
                return [call("invoke_action", name="list", args={})]
        if "calculate" in actions:  # Calculator tool
            if re.search(r"\bclear\b.*\bhistory\b", low):
                return [call("invoke_action", name="clear_history", args={})]
            if m := re.match(r"(?:convert |how many |what(?:'s| is) )?(-?\d*\.?\d+)\s*(.+?) (?:to|in|into) (.+?)\??$", text, re.I):
                return [call("invoke_action", name="convert", args={"value": float(m.group(1)), "from": m.group(2), "to": m.group(3)})]
            if m := re.match(r"(?:what(?:'s| is)|calculate|compute|work out|eval(?:uate)?)?:?\s*([-+*/^%().,\d\s×÷a-z]*\d[-+*/^%().,\d\s×÷a-z]*?)\s*\??$",
                             text, re.I):
                return [call("invoke_action", name="calculate", args={"expression": m.group(1).strip()})]
        if "add_timer" in actions:  # Timers tool
            unit = r"(\d+(?:\.\d+)?)[ -]?(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)"
            if re.search(r"\b(pomodoro|focus session)\b", low) and re.search(r"\b(start|add|begin|new|set)\b", low):
                return [call("invoke_action", name="add_timer", args={"kind": "pomodoro"})]
            if m := re.match(r"(?:start|add|create|new)(?: an?)?(?: new)? stopwatch(?: (?:called|named|for) ['\"]?(.+?)['\"]?)?$", text, re.I):
                return [call("invoke_action", name="add_timer", args={"kind": "stopwatch", "label": m.group(1) or ""})]
            if m := re.match(rf"(?:set|start|add|create|make)(?: an?| new)* {unit}(?: long)?(?: (.+?))? timer"
                             rf"(?: (?:for|called|named) ['\"]?(.+?)['\"]?)?$", text, re.I) \
                    or re.match(rf"(?:set |start |add )?(?:an? )?(?:new )?timer for {unit}(?:()) ?(?:(?:for|called|named) ['\"]?(.+?)['\"]?)?$",
                                text, re.I):
                label = (m.group(3) or m.group(4) or "").strip()
                return [call("invoke_action", name="add_timer",
                             args={"label": label[:1].upper() + label[1:], "duration": f"{m.group(1)}{m.group(2)[0].lower()}"})]
            if re.search(r"\b(how (?:long|much time)|time left|list (?:the |my )?timers)\b", low):
                return [call("invoke_action", name="list", args={})]
            if m := re.match(r"(pause|stop|start|resume|restart|reset)(?: the| my)?(?: (.+?))?(?: timer)?$", text, re.I):
                verb = {"stop": "pause", "resume": "start", "restart": "start"}.get(m.group(1).lower(), m.group(1).lower())
                return [call("invoke_action", name=verb, args={"timer": m.group(2) or ""})]
        if cards or "clear_done" in actions:
            calls = self._plan_kanban(text, low, cards, actions, call, find, order)
            if calls:
                return calls
        if m := re.match(r"set (?:the )?(.+?) (?:to|=) ['\"]?(.+?)['\"]?$", text, re.I):
            field = m.group(1).lower().replace(" ", "_")
            key = field if field in state else next(
                (k for k in state if field in k or k in field), None)
            if key:
                return [call("update_element", id=key, value=m.group(2))]

        if re.search(r"\bfill\b", low):
            empty = [k for k, v in state.items() if isinstance(v, str) and not v.strip()]
            return [call("update_element", id=k, value=f"(draft {k.replace('_', ' ')} from the offline mock model)")
                    for k in empty]
        return []

    @staticmethod
    def _plan_kanban(text, low, cards, actions, call, find, order) -> list[ToolCall]:
        if re.search(r"\bclear\b.*\bdone\b", low) and "clear_done" in actions:
            return [call("invoke_action", name="clear_done", args={})]

        if m := re.match(rf"move (?:the )?(?:card |task )?['\"]?(.+?)['\"]? (?:to|into) (?:the )?{COL_RE}(?: column)?$", low):
            if key := find(m.group(1)):
                col = _norm_col(m.group(2))
                return [call("update_element", id=key, value={**cards[key], "column": col, "order": order(col)})]

        if m := re.match(r"rename (?:the )?(?:card |task )?['\"]?(.+?)['\"]? to ['\"]?(.+?)['\"]?$", text, re.I):
            if key := find(m.group(1)):
                return [call("update_element", id=key, value={**cards[key], "title": m.group(2)})]

        if m := re.match(r"(?:delete|remove) (?:the )?(?:card |task )?['\"]?(.+?)['\"]?$", text, re.I):
            if key := find(m.group(1)):
                return [call("delete_element", id=key)]

        if m := re.match(rf"(?:add|create|new)(?: an?)?(?: new)?(?: card| task)?:? ['\"]?(.+?)['\"]?"
                         rf"(?: (?:to|in|into|under) (?:the )?{COL_RE}(?: column)?)?$", text, re.I):
            titles = [t.strip() for t in re.split(r",| and ", m.group(1)) if t.strip()]
            col = _norm_col(m.group(2)) if m.group(2) else "todo"
            base = order(col)
            return [call("update_element", id=f"card:{_slug(t)}-{uuid.uuid4().hex[:4]}",
                         value={"title": t[:1].upper() + t[1:], "column": col, "order": base + i})
                    for i, t in enumerate(titles)]
        return []

    def _summarize(self, messages: list[dict]) -> Completion:
        results = []
        for m in reversed(messages):
            if m["role"] != "tool":
                break
            results.append(json.loads(m["content"]))
        if shots := [r for r in results if r.get("screen")]:
            return Completion(content=f"Took a screenshot of your screen ({shots[0]['screen']}). I'm the mock "
                                      "model, so I can't actually read it — pick a vision model to act on it.",
                              provider=self.name, model=self.model)
        if found := [r for r in results if isinstance(r.get("result"), list)]:
            hits = found[0]["result"]
            titles = ", ".join(str(h.get("title", h)) for h in hits[:5]) if hits else "nothing"
            return Completion(content=f"Found {len(hits)}: {titles}.", provider=self.name, model=self.model)
        if answers := [r["result"]["answer"] for r in results if isinstance(r.get("result"), dict) and r["result"].get("answer")]:
            return Completion(content=" ".join(answers), provider=self.name, model=self.model)
        if failed := [r for r in results if r.get("error")]:
            return Completion(content=f"That didn't work: {failed[0]['error']}.", provider=self.name, model=self.model)
        blocked = [r for r in results if r.get("rejected")]
        ok = len(results) - len(blocked)
        parts = []
        if ok:
            parts.append(f"Done — applied {ok} change{'s' if ok != 1 else ''} to the canvas.")
        if blocked:
            ids = ", ".join(r["id"] for r in blocked)
            parts.append(f"I left {ids} alone because you're editing it right now.")
        return Completion(content=" ".join(parts) or "Nothing changed.", provider=self.name, model=self.model)

    @staticmethod
    def _help(state: dict) -> str:
        if any(k.startswith("event:") for k in state):
            return ("I'm the offline mock model. In the Planner try: \"add dentist on friday at 3pm\", \"what's on tomorrow?\", "
                    "\"move dentist to monday at 10am\", \"cancel dentist\" or \"show next week\".")
        if any(k.startswith(("sticky:", "shape:", "stroke:")) for k in state):
            return ("I'm the offline mock model. On the Whiteboard try: \"add stickies: ideas, risks and next steps\", "
                    "\"connect ideas to risks\", \"draw a red circle labelled Goal\", \"tidy up\" or \"clear the board\".")
        if "display" in state or any(k.startswith("calc:") for k in state):
            return ("I'm the offline mock model. In the Calculator try: \"what is 15% of 80?\", \"(12+8)*3\", "
                    "\"convert 72 F to C\" or \"10 km in miles\".")
        if any(k.startswith("timer:") for k in state):
            return ("I'm the offline mock model. In Timers try: \"set a 10 minute tea timer\", \"start a pomodoro\", "
                    "\"start a stopwatch\", \"pause tea\", \"reset tea\" or \"how long is left?\".")
        if any(k.startswith("cell:") for k in state):
            return ("I'm the offline mock model. In the Table try: \"set B3 to 50\", \"add a row with Taxi, 30, 1\", "
                    "\"add a column called Notes\" or \"sort by Total descending\".")
        if any(k.startswith("item:") for k in state):
            return ("I'm the offline mock model. In the Checklist try: \"add eggs, milk and bread\", "
                    "\"check off eggs\", \"sort by priority\" or \"clear done\".")
        if any(k.startswith("note:") for k in state):
            return ("I'm the offline mock model. In Notes try: \"write a note called Groceries saying - eggs\", "
                    "\"append - milk to Groceries\", or \"search notes for eggs\".")
        if any(k.startswith("card:") for k in state):
            return ("I'm the offline mock model, so I only understand simple commands: "
                    "\"add Write docs to doing\", \"move Write docs to done\", \"rename X to Y\", "
                    "\"delete X\", or \"clear done\". Connect Ollama or set a cloud API key for real reasoning.")
        return ("I'm the offline mock model. Try \"set goal to Ship the beta\" or \"fill the form\". "
                "Connect Ollama or set a cloud API key for real reasoning.")


def _extract(system: str, tag: str) -> dict:
    found = re.findall(rf"<{tag}>(.*?)</{tag}>", system, re.S)
    try:
        return json.loads(found[-1]) if found else {}
    except json.JSONDecodeError:
        return {}

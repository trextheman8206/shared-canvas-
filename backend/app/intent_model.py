"""A tiny intent model of your own: from what's typed so far, which of the app's tools you mean (or none).

It's a small linear classifier over word pieces and letter patterns (a few hashed features per word), trained here in a
few seconds with numpy: no graphics card, no PyTorch, about 1 MB, and a guess takes about a millisecond, so it keeps up
with every keystroke. It learns from:
  * the Shared Canvas tool-calling dataset (each conversation's first request, and which tool answered it),
  * a few extra ways of saying each thing, written here,
  * your own ⚡ actions (what you typed, and which tool ran),
and from the start of each request too, so it can guess before you've finished typing. Part of the examples are kept
back and only used to measure it; the score is saved with the model.

Retrained by itself when the dataset or your habits change (checked at most every few minutes), or with POST /api/intent/model.
"""
from __future__ import annotations

import json
import math
import random
import re
import threading
import time
import zlib
from pathlib import Path

import numpy as np

current: "IntentModel | None" = None  # the app's model, set by main.py (the AI uses it to offer the right tool)
DIM = 1 << 14
VERSION = 1
CONFIDENT = 0.6  # below this, a guess is never used
WORD = re.compile(r"[a-z0-9']+")

# More ways of asking, so it doesn't only know the dataset's wording. "none" is just as important: ordinary messages.
EXTRA = {
    "none": ["write me a poem about the sea", "explain how a for loop works", "what's the difference between a list and a set", "tell me a story",
             "help me plan a birthday party", "what should i cook tonight", "translate hello into french", "why is the sky blue", "fix this sentence for me",
             "summarise this paragraph", "give me ideas for a game", "how do i get better at drawing", "what does api mean", "thanks", "ok cool",
             "can you explain quantum computing simply", "write a cover letter for a cafe job", "make this email sound friendlier", "what is 25 times 4",
             "brainstorm names for my youtube channel", "how do neural networks learn", "let's make a snake game", "rewrite this to be shorter"],
    "web_search": ["look up the price of a ps5", "who won the game last night", "find the opening hours of the library", "search for cheap flights to rome",
                   "what's in the news today", "google the best budget headphones", "is it going to snow this weekend", "how much is bitcoin worth right now",
                   "what time does the store close", "find reviews of the new zelda"],
    "schedule_task": ["set a reminder for my dentist appointment", "wake me up at 6", "ping me in an hour about the oven", "don't let me forget the meeting at 3",
                      "every morning tell me my schedule", "schedule a check of my email at 8am", "alert me in 15 minutes", "remind me tomorrow to pay rent"],
    "terminal": ["is my laptop running hot", "how full is my hard drive", "what's eating my ram", "is the gpu being used", "how long has the pc been on",
                 "am i connected to the internet", "how warm is my computer", "what programs are running", "check my wifi", "how much charge does my phone have",
                 "is my battery charging", "what's my cpu at"],
    "smart_home": ["make the living room brighter", "lights off please", "set the thermostat to 21", "turn the heating up", "lock the front door",
                   "start the vacuum", "play music on the kitchen speaker", "dim the lights", "switch on the fan", "close the blinds"],
    "remember": ["note that i'm allergic to peanuts", "keep in mind i prefer dark mode", "don't forget my sister's name is ana", "save this: my locker is 214",
                 "make a note that i work late on fridays", "my favourite colour is green, remember it"],
    "open_canvas_tool": ["show me my kanban", "bring up the notes", "go to the whiteboard", "switch over to the checklist", "let's use the code editor", "pull up my board"],
    "gmail_search": ["did i get any emails today", "anything new in my inbox", "find the email about my order", "have i heard back from the school",
                     "show unread mail", "any messages from work"],
    "files": ["where did i save my resume", "find my tax pdf", "make a new folder for school", "rename the screenshot on my desktop", "what's in my downloads folder",
              "delete the old installer in downloads", "move my photos into pictures"],
    "computer": ["open spotify", "launch steam", "start discord for me", "go to youtube on my computer", "open notepad", "take a screenshot", "close this window"],
    "save_file": ["give me that as a text file", "save it as a file i can download", "make a python file that prints hello", "export the list as a file"],
    "datasets": ["download a dataset of math problems", "make training data for my model", "what datasets do i have", "add examples to my dataset",
                 "get wikitext", "start a dataset for teaching manners"],
    "automation": ["whenever i plug in my charger play music", "when my battery is low tell me", "every time a file lands in downloads sort it",
                   "when i open spotify turn the lights down"],
    "clipboard_history": ["what did i copy a minute ago", "paste the link i copied earlier", "find the text i copied this morning"],
    "picture_fix": ["make this picture sharper", "cut the background out of my photo", "upscale my logo", "remove the background from the cat picture"],
    "video_transcript": ["what does this youtube video say", "transcribe this video", "summarise this video for me", "get the captions of this clip"],
}
GUESS_CHIPS = {  # what to offer when the model is sure you mean a tool, but no pattern caught the wording
    "web_search": ("🔎 Search the web for this", "search the web for {text}"),
    "remember": ("🧠 Remember this", "remember that {text}"),
    "schedule_task": ("⏰ Make it a reminder", "remind me to {text}"),
}


def _feats(text: str) -> list[int]:
    words = WORD.findall(str(text).lower())
    found = [f"w:{w}" for w in words] + [f"b:{a}_{b}" for a, b in zip(words, words[1:])]
    for w in words:
        padded = f"#{w}#"
        found += [f"c:{padded[i:i + 3]}" for i in range(len(padded) - 2)]
    return sorted({zlib.crc32(f.encode()) % DIM for f in found})


def _first_request_and_tool(row: dict) -> tuple[str, str] | None:
    messages = row.get("messages") or []
    ask = next((m.get("content") for m in messages if m.get("role") == "user"), None)
    if not ask:
        return None
    calls = [c.get("function", c).get("name") for m in messages if m.get("role") == "assistant" for c in m.get("tool_calls") or []]
    calls = [c for c in calls if c != "ask_user"]
    return str(ask), (calls[0] if calls else "none")


class IntentModel:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.labels: list[str] = []
        self.w = self.b = None
        self.report: dict = {}
        self._lock = threading.Lock()
        self._checked = 0.0
        self.load()

    @property
    def ready(self) -> bool:
        return self.w is not None

    def load(self) -> None:
        try:
            found = np.load(self.path, allow_pickle=False)
            meta = json.loads(str(found["meta"]))
            if meta.get("version") == VERSION:
                self.w, self.b, self.labels, self.report = found["w"], found["b"], meta["labels"], meta.get("report", {})
        except (OSError, ValueError, KeyError):
            pass

    # -- learning ---------------------------------------------------------------------------------------
    @staticmethod
    def examples(dataset: Path | None, habits: dict | None, onboarding=None) -> list[tuple[str, str]]:
        rows: list[tuple[str, str]] = []
        if dataset and dataset.exists():
            with dataset.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    try:
                        found = _first_request_and_tool(json.loads(line))
                    except (ValueError, AttributeError):
                        continue
                    if found:
                        rows.append(found)
        rows += [(text, tool) for tool, texts in EXTRA.items() for text in texts]
        for entry in (habits or {}).values():
            if entry.get("tool"):
                rows += [(entry["text"], entry["tool"])] * min(3, int(entry.get("n", 1)))
        if onboarding is not None:  # your MCP servers' tools, learned from their own descriptions
            rows += onboarding.examples()
        return rows

    @staticmethod
    def _with_starts(rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Each request, and its start (from 60% of its words), so a guess can come before it's all typed."""
        out = []
        for text, tool in rows:
            out.append((text, tool))
            words = text.split()
            for n in range(max(3, math.ceil(len(words) * 0.6)), len(words)):
                out.append((" ".join(words[:n]), tool))
        return out

    def train(self, rows: list[tuple[str, str]], epochs: int = 18, seed: int = 7) -> dict:
        rng = random.Random(seed)
        unique = list(dict.fromkeys(rows))
        rng.shuffle(unique)
        cut = max(1, len(unique) // 7)
        held, kept = unique[:cut], unique[cut:]  # never trained on: what the score is measured with
        labels = sorted({t for _, t in unique})
        index = {t: i for i, t in enumerate(labels)}
        train = [(_feats(x), index[t]) for x, t in self._with_starts(kept)]
        counts = np.bincount([y for _, y in train], minlength=len(labels)).astype(np.float32)
        weight = (counts.sum() / (len(labels) * np.maximum(counts, 1))) ** 0.5  # rare tools count a bit more
        w = np.zeros((DIM, len(labels)), np.float32)
        b = np.zeros(len(labels), np.float32)
        for epoch in range(epochs):
            rng.shuffle(train)
            rate = 0.4 / (1 + epoch * 0.3)
            for feats, y in train:
                scores = w[feats].sum(0) + b
                scores -= scores.max()
                p = np.exp(scores)
                p /= p.sum()
                p[y] -= 1.0
                p *= weight[y] * rate
                w[feats] -= p
                b -= p
            w *= 1 - 1e-5  # a little shrink, so no one feature takes over
        self.w, self.b, self.labels = w, b, labels
        right = sure = sure_right = 0
        for text, tool in held:
            guess, p = self.predict(text)[0]
            right += guess == tool
            if p >= CONFIDENT:
                sure += 1
                sure_right += guess == tool
        self.report = {"trained": time.time(), "examples": len(kept), "checked_on": len(held), "accuracy": round(right / len(held), 3),
                       "confident_share": round(sure / len(held), 3), "confident_accuracy": round(sure_right / max(1, sure), 3), "tools": labels}
        return self.report

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(self.path.stem + ".part.npz")
        np.savez_compressed(part, w=self.w.astype(np.float32), b=self.b, meta=json.dumps({"version": VERSION, "labels": self.labels, "report": self.report}))
        part.replace(self.path)

    def refresh(self, dataset: Path | None, habits, onboarding=None) -> bool:
        """Trains again if the dataset, your ⚡ habits or your MCP servers' tools changed since (checked at most every
        5 minutes). Returns whether it did."""
        if time.time() - self._checked < 300 and self.ready:
            return False
        self._checked = time.time()
        # What it learns from, exactly (which files, how big, when changed): any difference means training again.
        signature = [[str(p), Path(p).stat().st_size, round(Path(p).stat().st_mtime)] if p and Path(p).exists() else [str(p), 0, 0]
                     for p in (dataset, getattr(habits, "path", None), getattr(onboarding, "path", None))]
        if self.ready and self.report.get("sources") == signature:
            return False
        with self._lock:
            self.train(self.examples(dataset, getattr(habits, "phrases", None), onboarding))
            self.report["sources"] = signature
            self.save()
        return True

    # -- guessing -----------------------------------------------------------------------------------------
    def predict(self, text: str) -> list[tuple[str, float]]:
        """The likeliest tools for what's typed, with how sure it is (0 to 1), best first."""
        if not self.ready or not str(text).strip():
            return [("none", 0.0)]
        feats = _feats(text)
        scores = (self.w[feats].sum(0) if feats else np.zeros(len(self.labels), np.float32)) + self.b
        p = np.exp(scores - scores.max())
        p /= p.sum()
        order = np.argsort(-p)[:3]
        return [(self.labels[i], float(p[i])) for i in order]

    def guess(self, text: str) -> tuple[str, float] | None:
        """The tool you mean, when it's sure enough and it's a tool; otherwise None."""
        tool, p = self.predict(text)[0]
        return (tool, p) if tool != "none" and p >= CONFIDENT and len(WORD.findall(text.lower())) >= 3 else None

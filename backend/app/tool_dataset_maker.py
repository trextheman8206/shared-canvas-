"""Makes a tool-calling dataset for Shared Canvas: conversations where the AI uses the app's real tools well.

Every example uses the tools exactly as the app gives them to the model (their real names, descriptions and settings),
in the standard shape for tool-calling training: {"messages": [...], "tools": [...]}. Each has the tools the app would
offer for that message plus a few others, so the model learns to pick the right one, and some need no tool at all, so it
learns not to reach for one when it should just answer. It includes steps that build on each other, tools that fail
and are recovered from, and asking first when something important is missing.

  python -m app.tool_dataset_maker [--out <dataset .jsonl>] [--count 900]

Saved as a dataset of your own (Models and training → Datasets), so you can read it, take rows out and add your own.
"""
from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

SYSTEM = ("You are the AI inside Shared Canvas, working with the person on their laptop. Use a tool when it gets the real answer "
          "or does the job; answer straight away when you already know. Never make up what a tool would return. Keep replies short and plain.")

CITIES = ["London", "Toronto", "Sydney", "Chicago", "Berlin", "Lagos", "Mumbai", "Austin", "Dublin", "Seattle", "Manila", "Denver"]
APPS = ["Spotify", "Blender", "Notepad", "Steam", "Discord", "Calculator", "File Explorer", "Godot", "VS Code", "OBS Studio", "Paint", "Netflix"]
SITES = [("YouTube", "https://www.youtube.com"), ("GitHub", "https://github.com"), ("Gmail", "https://mail.google.com"), ("Wikipedia", "https://en.wikipedia.org"),
         ("Hugging Face", "https://huggingface.co"), ("Kaggle", "https://www.kaggle.com"), ("Reddit", "https://www.reddit.com")]
FOLDERS = ["Downloads", "Desktop", "Documents", "Pictures", "Videos", "Music"]
HOME = "C:\\Users\\Sam"
ROOMS = ["kitchen", "bedroom", "living room", "office", "hallway", "garage"]
SENDERS = ["amazon", "my boss", "the bank", "Steam", "GitHub", "my landlord", "Netflix", "the school"]
CHORES = ["stretch", "drink some water", "call mum", "take the bins out", "check the oven", "start the backup", "join the stand-up", "take my medicine", "feed the cat"]
WHENS = [("in 20 minutes", "once"), ("at 7pm", "once"), ("tomorrow 8am", "once"), ("in 1 hour", "once"), ("at 9am", "daily"), ("at 6:30pm", "weekdays"), ("every hour", "hourly")]
FACTS = [("favourite show", "Arcane"), ("dog's name", "Biscuit"), ("coffee order", "a flat white, no sugar"), ("birthday", "the 14th of March"),
         ("preferred code style", "two-space indents and no semicolons"), ("main project", "a Godot platformer called Skyline"), ("timezone", "Central Time"),
         ("favourite game", "Hollow Knight"), ("work hours", "9 to 5, Monday to Friday")]
TOPICS = ["sorting algorithms", "Blender shortcuts", "Python list tricks", "first aid basics", "Spanish greetings", "Godot signals", "healthy breakfasts",
          "git commands", "three.js lighting", "budgeting tips", "Rust ownership", "CSS flexbox"]
QUESTIONS = [("What's 12 times 8?", "96."), ("What does HTML stand for?", "HyperText Markup Language."),
             ("Explain recursion in one sentence.", "Recursion is when a function solves a problem by calling itself on a smaller piece of it, until it reaches a case simple enough to answer directly."),
             ("How do I reverse a list in Python?", "Use `items.reverse()` to reverse it in place, or `items[::-1]` to get a reversed copy."),
             ("What's the difference between RAM and storage?", "RAM is fast, short-term memory for what's running right now and is cleared when the computer turns off. Storage (SSD or hard drive) keeps your files when it's off, but is slower."),
             ("Thanks, that worked!", "Great, glad it worked."), ("hi", "Hi! What are we working on?"),
             ("How many bytes are in a kilobyte?", "1,000 bytes in a kilobyte (kB). Windows often means 1,024 (a kibibyte) when it says KB."),
             ("What's a good name for a cat?", "Some ideas: Miso, Pepper, Juniper, Waffles or Moth."),
             ("Write a haiku about rain.", "Soft rain on the roof\nthe gutters hum their one note\nthe kettle answers"),
             ("Convert 5 miles to kilometres.", "5 miles is about 8.05 kilometres."),
             ("What's a for loop?", "A for loop repeats a block of code once for each item in a sequence, like each number in a range or each item in a list."),
             ("Is Python compiled or interpreted?", "Mostly interpreted: CPython compiles your code to bytecode, then runs that bytecode in its interpreter."),
             ("What does a GPU do?", "A GPU does many small calculations at once. It draws graphics, and it's also what makes training and running AI models fast."),
             ("What's the capital of Japan?", "Tokyo."), ("How many days are in a leap year?", "366."),
             ("What's a JSON file?", "A text file that stores data as named values, lists and nested objects, like {\"name\": \"Sam\", \"age\": 30}. Most programs can read it."),
             ("What's the shortcut to copy?", "Ctrl+C to copy, Ctrl+V to paste (Cmd on a Mac)."),
             ("What's 15% of 80?", "12."), ("Spell 'necessary'.", "N-E-C-E-S-S-A-R-Y."),
             ("What's the difference between a list and a tuple in Python?", "A list can be changed after it's made; a tuple can't. Use a tuple for fixed groups of values."),
             ("Give me a word that means happy.", "Joyful. Others: cheerful, glad, content."),
             ("What does CPU stand for?", "Central Processing Unit."),
             ("What is machine learning?", "Machine learning is teaching a computer by example: instead of writing the rules, you show it lots of data and it finds the patterns itself."),
             ("What's a dataset?", "A collection of examples a model learns from, like questions with their answers, or pictures with what's in them."),
             ("What is fine-tuning?", "Training an existing model a little more on your own examples, so it gets better at your particular task without starting from scratch."),
             ("good morning", "Good morning! What would you like to do today?"), ("ok", "Okay. Anything else?"),
             ("What's the boiling point of water?", "100°C (212°F) at sea level."), ("How do I comment out a line in Python?", "Put a # at the start of the line."),
             ("What's an API?", "A way for one program to ask another for something, like data or an action, using an agreed set of requests."),
             ("Tell me a joke.", "Why do programmers prefer dark mode? Because light attracts bugs."),
             ("What year did the first iPhone come out?", "2007."), ("Is a tomato a fruit?", "Yes, botanically it's a fruit, though it's cooked like a vegetable."),
             ("What's the plural of 'mouse'?", "Mice (and for computer mice, 'mouses' is sometimes used too).")]
DATA_TOPICS = [("blender-help", "answer Blender questions", "How do I add a cube in Blender?", "Press Shift+A in the 3D viewport, then choose Mesh → Cube."),
               ("polite-email", "write polite work emails", "Ask my manager for Friday off.", "Hi Alex,\n\nWould it be all right if I took this Friday off? My work is up to date and I'll make sure nothing's waiting on me.\n\nThanks,\nSam"),
               ("godot-help", "help with Godot 4 and GDScript", "How do I move a CharacterBody2D?", "Set its `velocity` in `_physics_process`, then call `move_and_slide()`."),
               ("kind-tutor", "explain maths simply to kids", "What is a fraction?", "A fraction is a part of something whole. If you cut a pizza into 4 equal slices, one slice is 1/4 of the pizza."),
               ("shell-helper", "explain Windows PowerShell commands", "How do I list files in a folder?", "Use `Get-ChildItem`, or its short name `ls`. Add `-Recurse` to include the folders inside it.")]
HF_SETS = [("Salesforce/wikitext", "wikitext-103-raw-v1", "train", ["text"]), ("tatsu-lab/alpaca", "default", "train", ["instruction", "input", "output", "text"]),
           ("openai/gsm8k", "main", "train", ["question", "answer"]), ("roneneldan/TinyStories", "default", "train", ["text"]),
           ("HuggingFaceH4/ultrachat_200k", "default", "train_sft", ["prompt", "prompt_id", "messages"])]


def specs() -> dict[str, dict]:
    """The real tools, exactly as the app gives them to the model."""
    from . import agent, web, jsontools, dataset_tool
    found = {}
    for name in dir(agent):
        value = getattr(agent, name)
        for t in value if isinstance(value, (list, tuple)) else [value]:
            if isinstance(t, dict) and isinstance(t.get("name"), str) and isinstance(t.get("parameters"), dict):
                found[t["name"]] = t
    for t in [*web.TOOLS, jsontools.TOOL, dataset_tool.TOOL]:
        found[t["name"]] = t
    return found


class Maker:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)
        self.tools = specs()
        self.common = [n for n in ("web_search", "read_page", "remember", "files", "computer", "save_file", "terminal", "schedule_task", "open_canvas_tool",
                                   "ask_user", "list_my_files", "task_notes") if n in self.tools]

    def pick(self, items):
        return self.r.choice(items)

    def offered(self, used: list[str]) -> list[dict]:
        """The tools used, plus a few others, shuffled: the model has to choose, as in the app."""
        names = list(dict.fromkeys([*used, *self.r.sample(self.common, k=min(len(self.common), self.r.randint(3, 6)))]))
        self.r.shuffle(names)
        return [{"type": "function", "function": self.tools[n]} for n in names if n in self.tools]

    def chat(self, user: str, steps: list[tuple], reply: str, extra_tools: list[str] = ()) -> dict:
        """steps: (tool name, arguments, result) in order; a step may be a list of them, called together."""
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
        used = list(extra_tools)
        for step in steps:
            group = step if isinstance(step, list) else [step]
            messages.append({"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {"name": n, "arguments": a}} for n, a, _ in group]})
            for n, _a, result in group:
                messages.append({"role": "tool", "name": n, "content": json.dumps(result, ensure_ascii=False)})
                used.append(n)
        messages.append({"role": "assistant", "content": reply})
        return {"messages": messages, "tools": self.offered(used)}

    # -- the kinds of conversation ------------------------------------------------------------------
    def weather(self):
        city = self.pick(CITIES)
        high, low, rain = self.r.randint(2, 31), self.r.randint(-5, 18), self.r.choice([5, 10, 20, 40, 60, 80])
        low = min(low, high - 3)
        day = self.pick(["tomorrow", "today", "this weekend"])
        return self.chat(self.pick([f"What's the weather in {city} {day}?", f"is it going to rain in {city} {day}", f"weather {city} {day}"]),
                         [("web_search", {"query": f"{city} weather {day}"}, {"ok": True, "results": [{"title": f"{city} weather forecast", "url": f"https://weather.example.com/{city.lower()}", "snippet": f"{day.capitalize()}: high {high}°C, low {low}°C, {rain}% chance of rain."}]})],
                         f"{city} {day}: a high of {high}°C and a low of {low}°C, with a {rain}% chance of rain." + (" Worth taking an umbrella." if rain >= 50 else ""))

    def lookup(self):
        thing, query, url, page, answer = self.pick([
            ("Python", "latest Python version", "https://www.python.org/downloads/", "The latest release is Python 3.14.1.", "The newest Python is 3.14.1 (from python.org's downloads page)."),
            ("Godot", "latest Godot release", "https://godotengine.org/news", "Godot 4.5.1 is now available, a maintenance release.", "The latest Godot is 4.5.1, a maintenance release."),
            ("Blender", "latest Blender version", "https://www.blender.org/download/", "Download Blender 5.0", "The latest Blender is 5.0, from blender.org."),
            ("Node.js", "Node.js current LTS version", "https://nodejs.org/en", "Node.js 24 LTS: recommended for most users.", "The current Node.js LTS is version 24."),
        ])
        return self.chat(self.pick([f"What's the newest version of {thing}?", f"latest {thing} version?", f"Is there a new {thing} out?"]),
                         [("web_search", {"query": query}, {"ok": True, "results": [{"title": f"{thing} downloads", "url": url, "snippet": page}]}),
                          ("read_page", {"url": url}, {"ok": True, "text": page})], answer)

    def remember(self):
        what, value = self.pick(FACTS)
        return self.chat(self.pick([f"Remember that my {what} is {value}.", f"fyi my {what} is {value}, remember that", f"Please keep in mind: my {what} is {value}"]),
                         [("remember", {"text": f"Their {what} is {value}."}, {"ok": True})],
                         self.pick([f"Got it: your {what} is {value}. I'll remember.", f"Saved. I'll remember your {what} is {value}."]))

    def reminder(self):
        chore = self.pick(CHORES)
        when, repeat = self.pick(WHENS)
        words = {"once": "", "daily": " every day", "weekdays": " every weekday", "hourly": ""}[repeat]
        ask = f"Remind me to {chore} {when}{words}." if repeat != "hourly" else f"Remind me to {chore} every hour."
        args = {"action": "add", "prompt": f"Remind them to {chore}.", "when": "in 1 hour" if repeat == "hourly" else when, "repeat": repeat}
        return self.chat(ask, [("schedule_task", args, {"ok": True, "id": f"t{self.r.randint(100, 999)}", "next": "set"})],
                         f"Done: I'll remind you to {chore} {when if repeat != 'hourly' else 'every hour'}{words}. The laptop needs to be on then.")

    def reminder_unclear(self):
        chore = self.pick(CHORES)
        return self.chat(f"Set a reminder to {chore}.",
                         [("ask_user", {"question": f"When should I remind you to {chore}?", "options": ["In 30 minutes", "This evening at 7pm", "Tomorrow at 9am"]}, {"answer": "Tomorrow at 9am"}),
                          ("schedule_task", {"action": "add", "prompt": f"Remind them to {chore}.", "when": "tomorrow 9am", "repeat": "once"}, {"ok": True, "id": "t512"})],
                         f"All set: I'll remind you to {chore} tomorrow at 9am.")

    def terminal(self):
        kind = self.pick(["ram", "battery", "disk", "gpu", "phone_battery", "cpu"])
        if kind == "ram":
            free, total = self.r.choice([3.1, 5.6, 7.9, 11.2]), 16
            return self.chat(self.pick(["How much memory is free?", "how much ram am i using", "Is my RAM full?"]),
                             [("terminal", {"target": "laptop", "command": "ram"}, {"ok": True, "output": f"Total {total} GB, used {total - free:.1f} GB, free {free} GB"})],
                             f"{free} GB of your {total} GB is free ({total - free:.1f} GB in use).")
        if kind == "battery":
            pct = self.r.randint(8, 100)
            plugged = self.r.random() < 0.5
            return self.chat(self.pick(["What's my battery at?", "battery?", "How much charge is left?"]),
                             [("terminal", {"target": "laptop", "command": "battery"}, {"ok": True, "output": f"{pct}% {'charging' if plugged else 'on battery'}"})],
                             f"Your laptop is at {pct}% and {'charging' if plugged else 'running on battery'}." + (" Worth plugging in soon." if pct < 20 and not plugged else ""))
        if kind == "disk":
            free = self.r.choice([12, 48, 103, 230])
            return self.chat(self.pick(["How much space is left on my drive?", "is my disk full", "Free disk space?"]),
                             [("terminal", {"target": "laptop", "command": "disk"}, {"ok": True, "output": f"C: {free} GB free of 476 GB"})],
                             f"Drive C: has {free} GB free out of 476 GB." + (" That's getting low." if free < 20 else ""))
        if kind == "gpu":
            used = self.r.choice([0.4, 2.1, 4.8, 5.6])
            return self.chat(self.pick(["How much graphics memory is in use?", "what's using my gpu", "Is the GPU busy?"]),
                             [("terminal", {"target": "laptop", "command": "gpu"}, {"ok": True, "output": f"NVIDIA GeForce RTX 3060 Laptop GPU: {used} of 6.0 GB used, {int(used * 15)}% busy"})],
                             f"Your RTX 3060 has {used} GB of its 6 GB in use and is {int(used * 15)}% busy.")
        if kind == "phone_battery":
            pct = self.r.randint(5, 100)
            return self.chat(self.pick(["What's my phone's battery at?", "phone battery?"]),
                             [("terminal", {"target": "phone", "command": "battery"}, {"ok": True, "output": f"{pct}%, not charging"})],
                             f"Your phone is at {pct}% and isn't charging.")
        busy = self.r.randint(3, 97)
        return self.chat(self.pick(["How busy is my processor?", "cpu usage?"]),
                         [("terminal", {"target": "laptop", "command": "cpu"}, {"ok": True, "output": f"{busy}% in use"})], f"Your processor is {busy}% busy right now.")

    def files(self):
        kind = self.pick(["search", "make_dir", "read_fail", "move"])
        folder = self.pick(FOLDERS)
        if kind == "search":
            pattern, word = self.pick([("*.pdf", "PDFs"), ("*.png", "PNG pictures"), ("*.blend", "Blender files"), ("*.mp4", "videos"), ("*.zip", "zip files")])
            names = [f"{w}{pattern[1:]}" for w in self.r.sample(["report", "invoice", "scene", "holiday", "backup", "notes", "level1", "draft"], 3)]
            return self.chat(self.pick([f"Find the {word} in my {folder}.", f"what {word} do i have in {folder}?", f"List my {word} in {folder}"]),
                             [("files", {"action": "search", "path": f"{HOME}\\{folder}", "pattern": pattern}, {"ok": True, "found": [f"{HOME}\\{folder}\\{n}" for n in names]})],
                             f"There are {len(names)} {word} in {folder}: " + ", ".join(names) + ".")
        if kind == "make_dir":
            name = self.pick(["Projects", "Receipts 2026", "Game Assets", "School", "Screenshots"])
            return self.chat(f"Make a folder called {name} on my Desktop.",
                             [("files", {"action": "make_dir", "path": f"{HOME}\\Desktop\\{name}"}, {"ok": True})], f"Made the folder {name} on your Desktop.")
        if kind == "read_fail":
            return self.chat("What's in my todo.txt?",
                             [("files", {"action": "read_text", "path": f"{HOME}\\Documents\\todo.txt"}, {"ok": False, "error": "No such file"}),
                              ("files", {"action": "search", "path": HOME, "pattern": "todo*.txt"}, {"ok": True, "found": [f"{HOME}\\Desktop\\todo.txt"]}),
                              ("files", {"action": "read_text", "path": f"{HOME}\\Desktop\\todo.txt"}, {"ok": True, "content": "- renew passport\n- email Jo the photos\n- finish level 3"})],
                             "It was on your Desktop, not in Documents. It says:\n- renew passport\n- email Jo the photos\n- finish level 3")
        name = self.pick(["setup.exe", "photo.jpg", "notes.pdf", "song.mp3"])
        to = self.pick([f for f in FOLDERS if f != "Downloads"])
        return self.chat(f"Move {name} from Downloads to {to}.",
                         [("files", {"action": "move", "path": f"{HOME}\\Downloads\\{name}", "to": f"{HOME}\\{to}\\{name}"}, {"ok": True})], f"Moved {name} to your {to} folder.")

    def computer(self):
        if self.r.random() < 0.5:
            app = self.pick(APPS)
            return self.chat(self.pick([f"Open {app}.", f"can you open {app}", f"Start {app} for me"]),
                             [("computer", {"action": "open_app", "name": app}, {"ok": True, "screen": f"{app} is open and in front."})], f"{app} is open.")
        name, url = self.pick(SITES)
        return self.chat(self.pick([f"Open {name} on my computer.", f"go to {name}", f"Take me to {name}"]),
                         [("computer", {"action": "open_url", "url": url}, {"ok": True, "screen": f"The browser shows {name}."})], f"{name} is open in your browser.")

    def save_file(self):
        what, name, text = self.pick([
            ("a shopping list for tacos", "taco-shopping-list.txt", "Taco night\n- tortillas\n- minced beef or beans\n- taco seasoning\n- lettuce\n- tomatoes\n- cheese\n- salsa\n- limes"),
            ("a Python script that prints the numbers 1 to 10", "count.py", "for n in range(1, 11):\n    print(n)\n"),
            ("a simple HTML page that says hello", "hello.html", "<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>Hello</title></head>\n<body><h1>Hello!</h1></body></html>\n"),
            ("a packing list for a weekend trip", "packing-list.txt", "Weekend trip\n- clothes for 2 days\n- toothbrush and toothpaste\n- phone charger\n- headphones\n- water bottle\n- snacks"),
            ("a batch file that opens Notepad", "open-notepad.bat", "@echo off\nstart notepad\n"),
        ])
        return self.chat(self.pick([f"Make me {what} as a file.", f"Can you write {what} and give me the file?"]),
                         [("save_file", {"name": name, "text": text}, {"ok": True, "file": name, "link": "shown in chat"})], f"Here's {name}: the download link is in the chat.")

    def smart_home(self):
        room = self.pick(ROOMS)
        device = f"{room.title()} Light"
        if self.r.random() < 0.6:
            on = self.r.random() < 0.5
            return self.chat(self.pick([f"Turn {'on' if on else 'off'} the {room} lights.", f"{room} lights {'on' if on else 'off'} please"]),
                             [("smart_home", {"action": "list", "words": room}, {"ok": True, "devices": [{"name": device, "state": "off" if on else "on"}]}),
                              ("smart_home", {"action": "control", "device": device, "do": "on" if on else "off"}, {"ok": True})],
                             f"The {room} lights are {'on' if on else 'off'}.")
        level = self.pick([20, 40, 60, 80])
        return self.chat(f"Dim the {room} lights to {level}%.",
                         [("smart_home", {"action": "control", "device": device, "do": "brightness", "value": str(level)}, {"ok": True})], f"The {room} lights are at {level}%.")

    def email(self):
        sender = self.pick(SENDERS)
        query = {"amazon": "from:amazon is:unread", "my boss": "from:alex@work.example is:unread", "the bank": "from:bank is:unread", "Steam": "from:steampowered is:unread",
                 "GitHub": "from:github is:unread", "my landlord": "from:landlord is:unread", "Netflix": "from:netflix is:unread", "the school": "from:school is:unread"}[sender]
        n = self.r.randint(0, 3)
        found = [{"id": f"m{self.r.randint(1000, 9999)}", "from": sender, "subject": s} for s in self.r.sample(["Your order has shipped", "Quick question", "Statement ready", "Reminder", "Weekly update"], n)]
        return self.chat(self.pick([f"Any unread emails from {sender}?", f"did {sender} email me?"]),
                         [("gmail_search", {"query": query}, {"ok": True, "messages": found})],
                         (f"No unread emails from {sender}." if not n else f"{n} unread from {sender}: " + "; ".join(f"“{m['subject']}”" for m in found) + ". Want me to open one?"),
                         )

    def canvas(self):
        tool, words = self.pick([("Kanban", "kanban board"), ("Notes", "notes"), ("Checklist", "checklist"), ("Code", "code editor"), ("Whiteboard", "whiteboard")])
        return self.chat(self.pick([f"Open the {words}.", f"switch to the {words}", f"Let's work in the {words}"]),
                         [("open_canvas_tool", {"tool": tool}, {"ok": True, "opened": tool})], f"The {words} is open on the canvas.")

    def command(self):
        name, does, prompt = self.pick([("standup", "sums up what I did yesterday", "Look at my notes and tasks from yesterday and write a three-line stand-up update: done, doing next, blocked."),
                                        ("tldr", "summarises a web page", "Read $ARGS and sum it up in five short bullet points."),
                                        ("fixgrammar", "fixes the grammar of my text", "Fix the spelling and grammar of this text, keeping my wording where it's fine: $ARGS"),
                                        ("weather", "tells me the weather", "What's the weather today in $ARGS? Keep it to one line.")])
        return self.chat(f"Make a /{name} command that {does}.",
                         [("save_command", {"name": name, "prompt": prompt, "about": does}, {"ok": True})], f"Done: type /{name} to use it.")

    def automation(self):
        folder = self.pick(["Downloads", "Desktop", "Pictures"])
        return self.chat(self.pick([f"Whenever a new file shows up in {folder}, sort it into the right folder.", f"auto-sort new files in my {folder}"]),
                         [("automation", {"action": "add", "when": "file_added", "what": folder, "prompt": "Sort this new file into the right folder: pictures to Pictures, documents to Documents, installers can stay."}, {"ok": True, "id": "a17"})],
                         f"Set up: each time a new file lands in {folder}, I'll sort it into the right folder.")

    def clipboard(self):
        url = self.pick(["https://github.com/godotengine/godot", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://docs.python.org/3/tutorial/"])
        return self.chat(self.pick(["What was that link I copied earlier?", "find the link i copied"]),
                         [("clipboard_history", {"words": "http"}, {"ok": True, "items": [{"text": url, "copied": "Thu 14:02"}]})], f"This one, copied on Thursday at 14:02: {url}")

    def picture(self):
        name = self.pick(["cat.jpg", "logo.png", "selfie.jpg", "product.png"])
        if self.r.random() < 0.5:
            return self.chat(f"Remove the background from {name} in my Pictures.",
                             [("picture_fix", {"action": "remove_background", "path": f"{HOME}\\Pictures\\{name}"}, {"ok": True, "saved": f"{HOME}\\Pictures\\{Path(name).stem}-no-background.png"})],
                             f"Done: it's saved as {Path(name).stem}-no-background.png next to the original.")
        return self.chat(f"Make {name} in my Pictures 4 times bigger.",
                         [("picture_fix", {"action": "upscale", "path": f"{HOME}\\Pictures\\{name}", "scale": 4}, {"ok": True, "saved": f"{HOME}\\Pictures\\{Path(name).stem}-4x.png"})],
                         f"Done: the bigger copy is {Path(name).stem}-4x.png, next to the original.")

    def research_to_file(self):
        topic = self.pick(TOPICS)
        return self.chat(f"Look up {topic} and save me a short cheat sheet.",
                         [("web_search", {"query": f"{topic} cheat sheet"}, {"ok": True, "results": [{"title": f"{topic.title()}: the essentials", "url": "https://example.com/guide", "snippet": f"A guide to {topic}."}]}),
                          ("read_page", {"url": "https://example.com/guide"}, {"ok": True, "text": f"The essentials of {topic}, with examples."}),
                          ("save_file", {"name": f"{topic.replace(' ', '-')}-cheat-sheet.md", "text": f"# {topic.title()} cheat sheet\n\n- Start with the basics\n- Practise with small examples\n- Keep this sheet close\n"}, {"ok": True})],
                         f"I read a guide on {topic} and saved a cheat sheet: the download link is in the chat.")

    def no_tool(self):
        ask, answer = self.pick(QUESTIONS)
        return {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ask}, {"role": "assistant", "content": answer}], "tools": self.offered([])}

    def dataset_make(self):
        name, purpose, ask, answer = self.pick(DATA_TOPICS)
        rows = [{"ask": ask, "answer": answer}]
        return self.chat(self.pick([f"Make a dataset to teach a model to {purpose}, and start it off with a few examples.", f"Start a training dataset called {name} for {purpose}."]),
                         [("datasets", {"action": "make", "name": name, "purpose": purpose}, {"ok": True, "made": name}),
                          ("datasets", {"action": "add", "name": name, "rows": rows}, {"ok": True, "added": len(rows), "rows_now": len(rows)})],
                         f"Made the dataset {name} and added a first example. Tell me more topics and I'll write more, or add your own under Models and training → Datasets.")

    def dataset_download(self):
        ident, config, split, columns = self.pick(HF_SETS)
        whole = self.r.random() < 0.5
        return self.chat(self.pick([f"Download {ident} {'all of it' if whole else 'just the first 1000 rows'}.", f"get me the {ident.split('/')[-1]} dataset{'' if whole else ', a small sample'}"]),
                         [("datasets", {"action": "download", "id": ident, "count": 0 if whole else 1000},
                           {"ok": True, "started": f"Downloading {ident} ({config}, {split}): {'all of it' if whole else 'the first 1,000 rows'}.", "columns": columns})],
                         f"It's downloading{' in full' if whole else ' (the first 1,000 rows)'}. Its columns are {', '.join(columns)}. It'll show in Models and training → Datasets when it's done.")

    def dataset_list(self):
        have = self.r.sample([("code-python", 1200), ("blender-help", 45), ("Salesforce_wikitext", 1801350), ("polite-email", 30), ("tatsu-lab_alpaca", 52002)], 3)
        return self.chat("What datasets do I have?",
                         [("datasets", {"action": "list"}, {"ok": True, "datasets": [{"name": n, "rows": r, "kinds": ["text"], "yours": r < 2000} for n, r in have]})],
                         "You have " + ", ".join(f"{n} ({r:,} rows)" for n, r in have) + ".")

    def video(self):
        url = self.pick(["https://www.youtube.com/watch?v=aircAruvnKk", "https://youtu.be/kCc8FmEb1nY"])
        return self.chat(f"What's this video about? {url}",
                         [("video_transcript", {"url": url}, {"ok": True, "title": "A gentle introduction", "text": "In this video we look at how neural networks learn, one layer at a time..."})],
                         "It's an introduction to how neural networks learn, going through them one layer at a time.")


KINDS = [("weather", 6), ("lookup", 5), ("remember", 6), ("reminder", 7), ("reminder_unclear", 3), ("terminal", 9), ("files", 9), ("computer", 6),
         ("save_file", 5), ("smart_home", 4), ("email", 4), ("canvas", 4), ("command", 3), ("automation", 3), ("clipboard", 2), ("picture", 3),
         ("research_to_file", 3), ("no_tool", 12), ("dataset_make", 4), ("dataset_download", 4), ("dataset_list", 2), ("video", 2)]


def make(count: int, seed: int = 7) -> list[dict]:
    """Each kind gets its share, so no one tool crowds out the rest. A kind with fewer different conversations than its
    share gives what it has (the same conversation twice teaches nothing more)."""
    m = Maker(seed)
    total = sum(w for _, w in KINDS)
    rows, seen = [], set()
    for kind, weight in KINDS:
        want, got, tries = round(count * weight / total), 0, 0
        while got < want and tries < want * 30:
            tries += 1
            row = getattr(m, kind)()
            key = json.dumps(row["messages"][1:], sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
            got += 1
    m.r.shuffle(rows)
    return rows


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="")
    p.add_argument("--count", type=int, default=900)
    a = p.parse_args()
    if a.out:
        out = Path(a.out)
    else:
        from .localai import big_data_root
        out = big_data_root() / "training" / "datasets" / "shared-canvas-tool-calling.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = make(a.count)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    out.with_suffix(".about.json").write_text(json.dumps({"mine": True, "kind": "text", "for": "Using Shared Canvas's tools (tool calling)", "created": time.time()}), "utf-8")
    print(json.dumps({"wrote": str(out), "rows": len(rows)}))


if __name__ == "__main__":
    main()

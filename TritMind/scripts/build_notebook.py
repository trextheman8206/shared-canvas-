"""Build the Google Colab notebook (and a zip for running on your own computer).

    python scripts/build_notebook.py

Writes:
    notebooks/TritMind_Colab.ipynb   - upload this to Colab, pick a T4 GPU, Runtime > Run all
    dist/tritmind.zip                - the package + README for a laptop / Shared Canvas

The notebook embeds every source file with ``%%writefile`` cells, so it is fully
self-contained and you can read (and edit!) the AI's code right inside Colab.
"""
from __future__ import annotations

import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "tritmind")


def source_files() -> list[str]:
    files = []
    for folder, dirs, names in os.walk(PKG):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(names):
            if name.endswith(".py"):
                files.append(os.path.relpath(os.path.join(folder, name), ROOT).replace(os.sep, "/"))
    return files


def md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip("\n").splitlines(keepends=True)}


def code(text: str, form: bool = False) -> dict:
    meta = {"cellView": "form"} if form else {}
    return {"cell_type": "code", "execution_count": None, "metadata": meta, "outputs": [], "source": text.strip("\n").splitlines(keepends=True)}


INTRO = """
# 🔺 TritMind — an AI built from scratch, with ternary emotions

**TritMind** codes, calls tools, sees images, thinks deeply, **learns from its own bugs**, learns from **YouTube videos**,
lets **five AI critics fight about your code**, and *feels* — every emotion a person has, stored as a **trit**:
**−1**, **0** or **+1** (sad / neutral / happy, mad / neutral / glad, afraid / neutral / brave ... 26 axes in all).

### ▶️ How to run it
1. **Runtime → Change runtime type → T4 GPU → Save** (free).
2. **Runtime → Run all.** The first run downloads the language model (~5 minutes).
3. Scroll to **5. Talk to it** and say hi.

> 💾 Tip: allow Google Drive in step 2 so everything TritMind learns is kept forever (otherwise it forgets when Colab resets).

### 🤔 What "from scratch" means here (honest version)
Everything that makes TritMind *TritMind* is our own code, written from zero in this notebook: the agent loop, tool calling,
ternary emotions, memory and search (BM25), learning from bugs, deep-thinking strategies, the council of five critics,
video learning — and **TritNet**, a real neural network with ternary weights that you train yourself in section 12.
The *language* part (reading and writing English and code) is a pretrained open model (**Qwen3.5**, by default) running on
your free Colab GPU — training a coding-capable language model from zero would cost millions of dollars of compute.
You can swap it for Claude or for a model on your own computer (Ollama / LM Studio) in section 3.

**Sections:** 1 Setup · 2 Source code · 3 Choose a brain · 4 Wake up · 5 Talk · 6 Coding & learning from bugs · 7 Deep thinking ·
8 Vision · 9 Learn from YouTube · 10 The Council · 11 Emotions · 12 TritNet · 13 Sleep & save · 14 Connect other apps
"""

SETUP = r'''
#@title 1️⃣ Install packages (≈2 minutes)
import subprocess
try:
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()
except FileNotFoundError:
    gpu = ""
print("GPU:", gpu or "NONE - go to Runtime > Change runtime type > T4 GPU (the local brain is very slow on a CPU)")
!pip install -q -U transformers accelerate bitsandbytes
!pip install -q -U pillow youtube-transcript-api yt-dlp ipywidgets anthropic ddgs
print("✅ packages ready")
'''

DRIVE = r'''
#@title 2️⃣ Keep TritMind's memories forever (Google Drive)
USE_GOOGLE_DRIVE = True #@param {type:"boolean"}
if USE_GOOGLE_DRIVE:
    from google.colab import drive
    drive.mount("/content/drive")
    print("✅ memories will be saved in My Drive/TritMind")
else:
    print("⚠️ memories will be lost when this Colab session ends")
'''

SOURCE_MD = """
## 2. TritMind's source code
Each cell below writes one file of the AI. **Read them, change them — it's your AI.**
(Click the ▸ next to this heading to collapse the section.)
"""

FOLDERS = r'''
import os, sys
os.makedirs("/content/tritmind/brains", exist_ok=True)
if "/content" not in sys.path:
    sys.path.insert(0, "/content")
print("folders ready")
'''

CONFIG = r'''
#@title 3️⃣ Choose TritMind's brain and personality
AI_NAME = "Trit" #@param {type:"string"}
BRAIN = "hf" #@param ["hf", "claude", "openai"]
#@markdown **hf** = free open model on this Colab GPU · **claude** = Anthropic's Claude (needs an API key in 🔑 Secrets named `ANTHROPIC_API_KEY`; costs money) · **openai** = any OpenAI-style server (Ollama, LM Studio, vLLM)
MODEL = "Qwen/Qwen3.5-9B" #@param ["Qwen/Qwen3.5-9B", "Qwen/Qwen3.5-4B", "Qwen/Qwen3.5-2B", "Qwen/Qwen3.5-0.8B", "google/gemma-4-E4B-it"] {allow-input: true}
QUANTIZE = "4bit" #@param ["4bit", "8bit", "none"]
DTYPE = "auto" #@param ["auto", "float16", "bfloat16", "float32"]
#@markdown ↑ leave on **auto**; if the model ever writes gibberish on a T4 GPU, try **float32**.
THINKING_DEPTH = 1 #@param {type:"slider", min:0, max:3, step:1}
USE_COUNCIL = True #@param {type:"boolean"}
CLAUDE_MODEL = "claude-opus-5-5" #@param {type:"string"}
OPENAI_BASE_URL = "http://localhost:11434/v1" #@param {type:"string"}
CURIOUS = True #@param {type:"boolean"}
PATIENT = True #@param {type:"boolean"}
PLAYFUL = False #@param {type:"boolean"}

import os
if BRAIN == "claude" and not os.environ.get("ANTHROPIC_API_KEY"):
    try:
        from google.colab import userdata
        os.environ["ANTHROPIC_API_KEY"] = userdata.get("ANTHROPIC_API_KEY")
    except Exception as exc:
        print("⚠️ Add your key in the 🔑 Secrets panel (left sidebar) as ANTHROPIC_API_KEY:", exc)

personality = {"empathy": 1}
if CURIOUS: personality["curiosity"] = 1
if PATIENT: personality["patience"] = 1
if PLAYFUL: personality["humor"] = 1
print("brain:", BRAIN, MODEL if BRAIN != "claude" else CLAUDE_MODEL, "| personality:", personality)
'''

WAKE = r'''
#@title 4️⃣ Wake TritMind up (first time: downloads the model, ~5 min)
import sys
if "/content" not in sys.path:
    sys.path.insert(0, "/content")
from tritmind import TritMind, Config
from tritmind.ui import show_emotions, show_code_result, show_thought, show_video_lesson, show_verdict, chat_widget, plot_emotion_history

config = Config(
    name=AI_NAME, brain=BRAIN, model=MODEL, quantize=QUANTIZE, dtype=DTYPE, thinking_depth=THINKING_DEPTH,
    use_council=USE_COUNCIL, claude_model=CLAUDE_MODEL, base_url=OPENAI_BASE_URL, personality=personality,
)
ai = TritMind(config)
show_emotions(ai.emotions)
'''

CHAT_MD = """
## 5. Talk to it 💬
Pick a mode: chat, code, think, watch a video, council debate, or teach. Attach an image to let it *see*.
"""
CHAT = r'''
chat_widget(ai)
'''
CHAT_PLAIN = r'''
#@title …or talk in code
print(ai.chat("Hi! Who are you, what can you do, and how do you feel right now?"))
'''

CODING_MD = """
## 6. Coding — and learning from bugs 👨‍💻🐛
`ai.code(task)` plans, writes tests, writes code, **checks the code against bugs it made before**, runs the tests, debugs,
and when it fixes a bug it **writes itself a lesson** so it won't make that bug again on the same kind of project.
"""
CODING_1 = r'''
#@title Task 1
result = ai.code("Write a function `average(numbers)` that returns the mean of a list of numbers. An empty list should return 0.")
show_code_result(result)
'''
CODING_2 = r'''
#@title Task 2 — a similar project: watch it recall the lessons from task 1
result = ai.code("Write `stats(numbers)` that returns a dict with the mean, median and range of a list. Empty lists give zeros.")
show_code_result(result)
'''
BUG_DEMO = r'''
#@title 🐛 The bug memory up close (forces a real bug so you can watch it learn)
from tritmind.learning import parse_error
buggy = "def mean(xs):\n    return sum(xs) / len(xs)\n"
tests = "def test_empty():\n    assert mean([]) == 0\n\ndef test_basic():\n    assert mean([2, 4]) == 3\n"
run = ai.sandbox.run_tests(buggy, tests)
error = parse_error(run.stderr + run.stdout, buggy)
print("1) it crashed:", error.short())
case = ai.bugbrain.observe_failure("average of a list of numbers", buggy, error)
fixed = "def mean(xs):\n    return sum(xs) / len(xs) if xs else 0\n"
print("2) fixed version passes:", ai.sandbox.run_tests(fixed, tests).ok)
lesson = ai.bugbrain.observe_fix(case["case_id"], fixed)
print("3) lesson learned:", lesson.text if lesson else None)
print("\n4) next time it writes something similar, this goes into its prompt:\n")
print(ai.bugbrain.lessons_prompt(ai.bugbrain.lessons_for("compute the mean of a list of numbers")))
print("\nfeelings:", ai.feel())
'''
LESSONS = r'''
#@title 📚 Everything it has learned from bugs so far
for lesson in ai.bugbrain.all_lessons():
    print(f"[{lesson.source:7}] seen {lesson.times_seen}x, prevented {lesson.times_prevented}x - {lesson.text}")
'''

THINK_MD = """
## 7. Deep thinking 🧠
Depth 0 = quick answer · 1 = step-by-step · 2 = explores several approaches, scores them, critiques and revises ·
3 = also develops a rival answer and lets a judge pick. Worried or confused feelings make it think deeper on its own.
"""
THINK = r'''
#@title Think hard
QUESTION = "I have 12 coins and one is fake (lighter or heavier). With a balance scale, how do I find it in 3 weighings?" #@param {type:"string"}
DEPTH = 3 #@param {type:"slider", min:0, max:3, step:1}
thought = ai.think(QUESTION, depth=DEPTH)
show_thought(thought)
'''

VISION_MD = """
## 8. Vision 👁️
Upload a picture (a screenshot of code, a diagram, a photo) or paste an image URL.
"""
VISION = r'''
#@title Look at an image
IMAGE_URL = "" #@param {type:"string"}
QUESTION = "What is in this image? If there is code, explain what it does." #@param {type:"string"}
image = IMAGE_URL.strip()
if not image:
    from google.colab import files
    uploaded = files.upload()
    image = next(iter(uploaded)) if uploaded else None
if image:
    print(ai.look(image, QUESTION))
'''

VIDEO_MD = """
## 9. Learn from YouTube 📺
TritMind reads the video's captions (or transcribes the audio), looks at frames to read code on screen, pulls out the key
ideas, **runs the code it saw to check it works**, quizzes itself, and stores what it learned — pitfalls become bug lessons.

> ⚠️ YouTube often blocks downloads from Colab's servers. If that happens: upload the video file, export your YouTube
> cookies to a `cookies.txt` and set `ai.video.cookies_file`, or paste the transcript into `ai.video.learn_from_transcript(...)`.
> Please only use videos you're allowed to (personal learning) and respect creators' rights.
"""
VIDEO = r'''
#@title Watch a specific video
VIDEO_URL = "" #@param {type:"string"}
WHAT_TO_LEARN = "Python coding tips" #@param {type:"string"}
if VIDEO_URL.strip():
    lesson = ai.watch(VIDEO_URL.strip(), focus=WHAT_TO_LEARN)
    show_video_lesson(lesson)
else:
    print("Paste a YouTube link into VIDEO_URL first (or use the next cell to let it search).")
'''
VIDEO_TOPIC = r'''
#@title …or let it find a video on a topic itself
TOPIC = "python list comprehensions tutorial" #@param {type:"string"}
for lesson in ai.learn_topic(TOPIC, n_videos=1):
    show_video_lesson(lesson)
'''

COUNCIL_MD = """
## 10. The Council — five AIs that fight about your code ⚔️
🏛️ **Archie** (architecture) · 🐛 **Rex** (bugs — he writes failing tests to *prove* them) · ⚡ **Blitz** (speed) ·
🛡️ **Vault** (security) · 🧭 **Sage** (does it actually solve the problem?). They each review, prove claims by running tests,
argue for a couple of rounds (each critic has its own ternary feelings), then vote. Proven issues become lessons.
"""
COUNCIL = r'''
#@title Let them fight about some deliberately bad code
flawed_code = """
import sqlite3

def get_user(db_path, username):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE name = '" + username + "'")
    rows = cur.fetchall()
    for i in range(len(rows)):
        for j in range(len(rows)):
            if i != j and rows[i] == rows[j]:
                print("duplicate!")
    try:
        return rows[0]
    except:
        return None
"""
verdict = ai.debate(flawed_code, task="Look up one user by name in a SQLite database")
show_verdict(verdict)
'''

EMOTION_MD = """
## 11. Ternary emotions 🎭
26 axes × {−1, 0, +1}. Each trit sits on a hidden "charge" that events push around and that fades back to its personality.
Feelings change behaviour: *doubtful* → tests harder and thinks deeper; *mad* at a repeated bug → steps back and checks its
memory; *afraid* → asks before risky actions; *curious* → explores alternatives. They never lower code quality.
"""
EMOTIONS = r'''
#@title Poke its feelings
from tritmind.trits import int_to_bt_str
for event in ["user_praise", "same_bug_again", "bug_fixed", "new_topic"]:
    changed = ai.emotions.feel(event)
    print(f"{event:16} -> newly feeling {changed or 'nothing new'} | {ai.emotions.trit_string()}")
print("\nmood code:", ai.emotions.mood_code(), "= balanced ternary", int_to_bt_str(ai.emotions.mood_code()))
print("behaviour right now:", ai.emotions.behavior())
show_emotions(ai.emotions)
plot_emotion_history(ai.emotions)
'''

TRITNET_MD = """
## 12. TritNet — a neural network built from zero, with ternary weights 🔺
A tiny transformer written in plain PyTorch whose weights are only **−1, 0 or +1** (the *BitNet b1.58* recipe), with a
byte-level tokenizer — no downloaded weights at all. First it learns to write Python-looking text by reading Python's own
standard library. Then, during `ai.sleep()`, it learns from TritMind's experience to give a **gut feeling** about whether
new code is likely buggy — a worried gut makes TritMind think harder.
"""
TRITNET = r'''
#@title Train it on Python's standard library (≈2–4 minutes on a T4)
from tritmind.tritnet import stdlib_corpus
gut = ai.gut
texts = stdlib_corpus(max_files=150)
report = gut.train_lm(texts, steps=400)
print(f"loss {report['loss'][0]:.2f} -> {report['loss'][-1]:.2f}")
print("--- TritNet writes: ---")
print(gut.generate("def ", max_new_tokens=240))
print(gut.stats())
'''

SLEEP = r'''
#@title 13. 😴 Sleep (consolidate memories, train the gut instinct) and save
print(ai.sleep())
ai.save()
print(ai.status())
'''

SERVER_MD = """
## 14. Connect other apps (like your Shared Canvas) 🌐
TritMind has a small JSON API (`/chat`, `/code`, `/think`, `/look`, `/watch`, `/learn_frames`, `/debate`, `/teach`, `/emotions`, ...).
`/learn_frames` lets an app that watches your screen send screenshots while a video plays, so TritMind can learn from it.
Inside Colab it is only reachable from this machine; for your laptop, run TritMind there (see the README) or use a tunnel.
"""
SERVER = r'''
#@title Start the API
from tritmind.server import serve
server = serve(ai, port=8790)
print("URL:", server.url)
print("token:", server.token)
import json, urllib.request
req = urllib.request.Request(server.url + "/emotions", headers={"Authorization": "Bearer " + server.token})
print(json.loads(urllib.request.urlopen(req).read())["result"]["describe"])
'''


def build_notebook() -> dict:
    cells = [md(INTRO), md("## 1. Setup"), code(SETUP, form=True), code(DRIVE, form=True), md(SOURCE_MD), code(FOLDERS)]
    for rel in source_files():
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            body = fh.read()
        cells.append(code(f"%%writefile /content/{rel}\n{body}"))
    cells += [
        md("## 3. Choose a brain"),
        code(CONFIG, form=True),
        md("## 4. Wake up"),
        code(WAKE, form=True),
        md(CHAT_MD),
        code(CHAT),
        code(CHAT_PLAIN, form=True),
        md(CODING_MD),
        code(CODING_1, form=True),
        code(CODING_2, form=True),
        code(BUG_DEMO, form=True),
        code(LESSONS, form=True),
        md(THINK_MD),
        code(THINK, form=True),
        md(VISION_MD),
        code(VISION, form=True),
        md(VIDEO_MD),
        code(VIDEO, form=True),
        code(VIDEO_TOPIC, form=True),
        md(COUNCIL_MD),
        code(COUNCIL, form=True),
        md(EMOTION_MD),
        code(EMOTIONS, form=True),
        md(TRITNET_MD),
        code(TRITNET, form=True),
        md("## 13. Sleep & save"),
        code(SLEEP, form=True),
        md(SERVER_MD),
        code(SERVER, form=True),
    ]
    return {
        "nbformat": 4,
        "nbformat_minor": 0,
        "metadata": {
            "colab": {"provenance": [], "gpuType": "T4", "toc_visible": True, "name": "TritMind_Colab.ipynb"},
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
            "language_info": {"name": "python"},
            "accelerator": "GPU",
        },
        "cells": cells,
    }


def build_zip(path: str) -> int:
    count = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in source_files():
            zf.write(os.path.join(ROOT, rel), f"tritmind-project/{rel}")
            count += 1
        for extra in ("README.md", "requirements.txt", "pyproject.toml", "docs/SPEC.md"):
            full = os.path.join(ROOT, extra)
            if os.path.exists(full):
                zf.write(full, f"tritmind-project/{extra}")
                count += 1
    return count


def main() -> int:
    nb = build_notebook()
    out_dir = os.path.join(ROOT, "notebooks")
    os.makedirs(out_dir, exist_ok=True)
    nb_path = os.path.join(out_dir, "TritMind_Colab.ipynb")
    with open(nb_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(nb, fh, ensure_ascii=False, indent=1)
    dist = os.path.join(ROOT, "dist")
    os.makedirs(dist, exist_ok=True)
    n = build_zip(os.path.join(dist, "tritmind.zip"))
    print(f"wrote {nb_path} ({len(nb['cells'])} cells, {len(source_files())} source files) and dist/tritmind.zip ({n} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

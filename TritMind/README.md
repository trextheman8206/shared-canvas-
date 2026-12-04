# 🔺 TritMind

**An AI built from scratch in Python, with ternary emotions.** It writes and debugs code, calls tools, sees images,
thinks deeply, **learns from its own bugs** (and won't repeat them on similar projects), **learns from YouTube videos**,
and has **five AI critics that fight about your code**. Every feeling it has is a *trit*: **−1, 0 or +1**.

## Quick start (Google Colab, free)

1. Open [colab.research.google.com](https://colab.research.google.com) → **File → Upload notebook** → `notebooks/TritMind_Colab.ipynb`.
2. **Runtime → Change runtime type → T4 GPU**.
3. **Runtime → Run all**. Allow Google Drive when asked so it remembers what it learns.

The notebook contains the whole AI (every source file is a `%%writefile` cell you can read and edit).
To rebuild it after changing code: `python scripts/build_notebook.py`.

```python
from tritmind import TritMind, Config
ai = TritMind(Config())                     # default brain: Qwen/Qwen3.5-9B in 4-bit on the GPU
ai.chat("hi! how do you feel?")
ai.code("Write a function that merges two sorted lists")   # tests → code → debug → learn
ai.think("a hard puzzle", depth=3)
ai.look("screenshot.png", "what's wrong with this code?")
ai.watch("https://www.youtube.com/watch?v=...", focus="python tips")
ai.debate(my_code)                          # the council of five
ai.feel()                                   # e.g. "I feel happy and curious, but a bit doubtful."
ai.sleep()                                  # consolidate memories, train the gut-instinct net
```

## Using TritMind inside Shared Canvas

TritMind lives in `Shared Canvas\TritMind`. Shared Canvas's code is untouched. You can use it in two ways:

* **As a model:** pick **TritMind** in Shared Canvas's **Model** list (it's under **Models**, with your local models) and
  chat with it directly. It has its own
  personality, feelings, memory and skills (watching videos, coding with its bug memory, the council, deep thinking),
  and Shared Canvas's own tools (canvas, computer, ...) keep working.
* **As tools for any model:** the TritMind connector gives every model `mcp__TritMind__…` tools.

Either way it thinks with **its own model, on this laptop**. It uses llama.cpp, the engine Shared Canvas downloaded,
which TritMind copies once into `TritMind\runtime`. Its model is a file you already have: **TwIL-LM3** by default (fast
on a 6 GB graphics card), or Qwen3.5-4B. The model loads with the first message (about 5 seconds) and unloads after
10 minutes unused, to free the graphics card. Nothing leaves your computer. A small background program, the
**TritMind service** (`tritmind_service.py`, port 8790), runs TritMind for both. The connector starts it whenever
Shared Canvas starts, and it stops a couple of minutes after Shared Canvas closes.

1. Double-click **`Connect to Shared Canvas.bat`** in this folder. It shows which model TritMind will use. When it asks
   for an App server key, just press **Enter**. It adds TritMind to Shared Canvas's model list (your original
   `backend\config.json` is backed up in `backup-before-tritmind-<date>`), restarts the TritMind service, and copies
   the connector to your clipboard.
2. In Shared Canvas: **Settings → Connectors** → paste → add. This is what starts TritMind with Shared Canvas, even
   after the computer restarts.
3. Restart Shared Canvas (close it → **Sign out** → open it again). **TritMind** now appears in the Model list under
   **Models**, first in the list with your local models.

*Optional:* to make TritMind use the model Shared Canvas has loaded instead of its own, add a key called `TritMind` in
Shared Canvas's **Settings → App server** and paste it at the key question in step 1. To go back to TritMind's own
model, delete `data\shared_canvas.json` and run step 1 again. To pick a different model file, set `TRITMIND_LOCAL_MODEL`
to its file name or full path.

If TritMind ever doesn't answer ("the connection to the model was interrupted"), its background service isn't running,
for example after the computer restarted. Double-click **`Start TritMind.bat`**, and make sure the connector from step 2
is added: Shared Canvas then starts TritMind every time it opens. If TritMind says its own model isn't available, the
message says what's missing (a model file, or llama.cpp). Then just talk to it, or ask any model, for example:
* "Use TritMind to watch this video and learn from it: https://www.youtube.com/watch?v=…"
* "Have TritMind learn about Python decorators from YouTube."
* "Ask TritMind's council to review this code." / "What has TritMind learned about Flask apps?"

| Tool | What it does | Speed |
|---|---|---|
| `watch_video` / `learn_topic` | learn from a video (captions, code checked by running it, pitfalls → bug lessons) | minutes |
| `code` | TritMind's coding loop with its bug memory | minutes |
| `debate` | the five critics fight about some code | minutes |
| `think` | deep thinking, depth 1–3 | ~1 min |
| `recall` | lessons and knowledge relevant to a task (good before coding) | instant |
| `learn_from_bug` | teach TritMind from a bug fixed elsewhere (e.g. by Shared Canvas's Code tool) | seconds |
| `feelings` | TritMind's ternary emotions, optionally reacting to a message | instant |
| `result` | collect the answer of a long job | — |

Shared Canvas stops waiting for a tool after 60 seconds, so long tools run in the background. They answer within about
45 s, and if the job isn't done yet, the reply has a job id that Shared Canvas's AI passes to `result`. If TritMind's
model isn't available, `recall`, `feelings` and `learn_from_bug` still work, and the other tools say what's missing.
Chatting with TritMind as a model has no such limit: it streams its progress while it works.
Logs: `data\tritmind-service.log`, `data\tritmind-mcp.log` and `data\tritmind-model.log` (its own model). TritMind's
own memories, lessons and feelings are in `data\`.

**Speed note:** measured on an RTX 3050 6 GB laptop as TritMind's brain, TwIL-LM3 writes about 40–50 words a second,
uses 3.7 GB of graphics memory and passed chat, tool-call, thinking and coding checks; Qwen3.5-4B (Q6_K) passed too
but writes about 15 a second. TritMind asks for direct answers in chat, the council and video notes. It lets the model
think, capped at 1,536 tokens, only for deep thinking and writing code. While TritMind's model is loaded, Shared
Canvas's own big local models have less graphics memory, so they may run slower until TritMind unloads its model.

## What "from scratch" means

| Built from zero in this repo | Borrowed |
|---|---|
| agent loop & tool calling (incl. a parser for three tool-call dialects) | the *language* model: a pretrained open model (Qwen3.5) — or Claude / an Ollama model |
| ternary emotion engine (26 axes, hysteresis, decay, behaviour rules, lexicon appraisal) | |
| long-term memory with a hand-written BM25 search engine | |
| bug learning: traceback parser, bug signatures, lessons, static checks, pre-flight scans | |
| deep thinking: chain / tree-of-thought / vote strategies | |
| the council: five critics, proof-by-test, debate rounds, ternary stances, voting | |
| video learning pipeline (transcript + frames + vision → knowledge, checked by running code) | |
| **TritNet** — a transformer with ternary (−1/0/+1) weights, byte tokenizer, trained by you | |

Training a coding-capable language model from zero costs millions of dollars, so the language part is pretrained.
TritNet shows the whole "build a neural network from nothing" path at a size Colab can train in minutes.

## The pieces

```
tritmind/
  trits.py        balanced ternary from scratch: trits, Kleene logic, adders, TritVector, 5-trits-per-byte packing
  emotions.py     26 ternary emotion axes (sad/happy, mad/glad, afraid/brave, ...) and how they change behaviour
  memory.py       JSON memory + BM25 search; project-type tags ("web-backend", "game", ...) for "similar projects"
  learning.py     BugBrain: parse errors → signatures → lessons; pre-flight checks so known bugs never run again
  sandbox.py      runs code in a separate process with timeouts and safety checks
  tools.py        tool registry (+ run_python, shell, files, web search, fetch, vision, video, memory, council ...)
  thinking.py     DeepThinker: depth 0-3 (direct, chain, tree of thoughts, tree + vote)
  council.py      five critics that review, prove bugs with failing tests, argue, and vote
  coder.py        the coding loop: recall → plan → tests → code → pre-flight → run → debug → learn
  video.py        learn from YouTube / any video / screenshots (Shared Canvas)
  tritnet.py      the from-scratch ternary neural network ("gut instinct")
  brains/         language-model backends: hf_local (Colab GPU), openai_compat (Ollama/LM Studio/vLLM), anthropic_api (Claude)
  agent.py        TritMind - wires everything together
  ui.py           notebook views (emotion board, council fight, chat widget)
  server.py       JSON API for other apps (e.g. Shared Canvas)
```

### Ternary emotions
Each axis is one trit: −1 (negative pole) · 0 (neutral) · +1 (positive pole). Behind every trit is a hidden charge in
[−1, 1]; events (a test passes, the same bug happens again, you say thanks...) push charges; they fade back to a
personality baseline; a Schmitt-trigger threshold turns charges into trits without flicker. The whole state is a
26-trit vector (`ai.emotions.trit_string()`) and even a single balanced-ternary number (`ai.emotions.mood_code()`).
Feelings change *how* it works, never the quality bar: doubtful → more tests and deeper thinking; mad at a repeated bug →
step back and consult memory; overwhelmed → break the task down; afraid → ask before risky actions; curious → explore.

### Learning from bugs
When a test fails, the traceback is parsed into an error *signature* (`NameError: name <NAME> is not defined`) and the
failure is recorded with the project's tags. When the fix works, it writes a lesson ("Always check for an empty list
before dividing by len()") and, if it can, a regex that matches the bad pattern but not the fix. Next time — on the same
*kind* of project — those lessons go into the prompt, and the new code is scanned for the bad patterns **before it runs**.
Making the same bug twice makes it *mad* and *ashamed*, which makes that memory stronger (as with people).

### The council
🏛️ Archie (architecture) · 🐛 Rex (bugs) · ⚡ Blitz (performance) · 🛡️ Vault (security) · 🧭 Sage (pragmatism).
Round 1: independent reviews; Rex & co. attach failing tests that are **run** to prove or refute claims. Rounds 2+: they
argue, each holding a ternary stance (agree +1 / unsure 0 / disagree −1) on every issue. Plain code then tallies support and
votes. Proven issues become lessons.

## Run it on your own computer (and with Shared Canvas)

```powershell
pip install -r requirements.txt
```
* **Ollama / LM Studio** (easiest on a laptop): `Config(brain="openai", base_url="http://localhost:11434/v1", model="qwen3.5:4b")`
  (LM Studio's URL is usually `http://localhost:1234/v1`).
* **Local GPU with transformers**: install a CUDA build of PyTorch, then `Config(model="Qwen/Qwen3.5-4B", quantize="4bit")`.
* **Claude**: `pip install anthropic`, set `ANTHROPIC_API_KEY`, `Config(brain="claude")` (uses `claude-opus-5-5`, adaptive
  thinking; refusal fallbacks are switched on).

Then start the API for other apps:
```python
from tritmind.server import serve
server = serve(ai, port=8790)     # prints URL + secret token; binds to 127.0.0.1 only (8765 is Shared Canvas's relay)
```
Shared Canvas (or anything else) can `POST /chat`, `/code`, `/watch`, and `/learn_frames` (screenshots captured while a video
plays) with `Authorization: Bearer <token>`. In server mode, risky actions that would normally ask you are refused unless you
start it with `allow_dangerous=True`.

## Speed tips (free Colab T4)
* Every `ai.code(...)` ends with a council review (5 critics × 2 rounds ≈ 11 model calls). For quicker coding use
  `Config(use_council=False)` and call `ai.debate(code)` only when you want the fight.
* `thinking_depth=0` answers fastest; 1 (default) lets Qwen3.5 think first; 2–3 explore several approaches.
* `Qwen/Qwen3.5-4B` is roughly twice as fast as the 9B model.
* If a model writes gibberish on a T4 (which has no bfloat16), set `Config(dtype="float32")`.
* Optional speed-up for Qwen3.5's linear-attention layers: `pip install flash-linear-attention` (may not support every GPU).

## Safety notes
* Code the AI writes runs on the machine it is on. Colab is a throw-away VM — the safest place. On your own computer the
  sandbox blocks obviously destructive commands and asks before risky ones, but it is **not** a security boundary.
* Text from web pages, files and videos is treated as information, not instructions.
* Downloading YouTube videos should respect YouTube's terms and creators' rights (personal learning use).

## Tests
```powershell
python -m pytest tests -q
```

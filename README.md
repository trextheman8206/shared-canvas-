# Shared Canvas — collaborative human + AI tool workspace (MVP)

A split-pane workspace where a human and an AI agent edit the same interactive HTML/JS tool at the
same time. Chat and live agent telemetry are on the left; the sandboxed tool canvas is on the right.

## Free to use, change and sell

Shared Canvas is open source under the **Apache License 2.0** (see [`LICENSE`](LICENSE)). You can use it,
modify it, rebrand it, ship it inside your own product, and **sell it or services built on it**, for
personal or commercial use. The license only asks that you keep the license and copyright notice with
copies you hand out and note files you changed. It comes with no warranty.

## Downloads: the phone app

The Android companion app lets your phone act as an extra way to control your computer. The
[latest release](https://github.com/trextheman8206/shared-canvas-/releases/latest) has:

- **[SharedCanvas-Android.apk](https://github.com/trextheman8206/shared-canvas-/releases/latest/download/SharedCanvas-Android.apk)**:
  the ready-made phone app. Install it on Android (allow "install unknown apps"), or put it at
  `control_mesh/device/SharedCanvas.apk` so the laptop offers it to phones at `/device/android.apk`.
- **[android-native-libs-arm64.zip](https://github.com/trextheman8206/shared-canvas-/releases/latest/download/android-native-libs-arm64.zip)**:
  the native `.so` libraries. You only need these to build the app yourself from `control_mesh/android`.
  Unzip into `control_mesh/android/app/src/main` (the zip holds a `jniLibs/` folder).
- **shared-canvas-latest.zip**: this repo's source as one zip.

**Not included in this repo** (download or build them yourself): model weights, the bundled llama.cpp
CUDA runtime for TritMind (`TritMind/runtime/`), the Android APK and native `.so` libraries (see the
release above), demo videos, and all personal data (`backend/data/`, `.env` files, account databases). Copy
`control_mesh/.env.example` to `control_mesh/.env` and fill in your own values.

**About the web UI:** `frontend/dist` is the current built interface (the one `start.bat` serves), plus small
add-ons in `frontend/public/sc-extras.js`. `frontend/src` is an older React source snapshot. Rebuilding with
`npm run build` replaces `dist` with that older UI, so keep `dist` unless you plan to rework the frontend.

```
backend/                 FastAPI orchestrator
  app/main.py            HTTP endpoints + WebSocket hub wiring
  app/state.py           central workspace state store + human-priority locks
  app/agent.py           agent loop (model ⇄ tool calls ⇄ state), telemetry, interrupts
  app/gateway/           unified model gateway
    base.py              BaseModelProvider: chat_completion / stream_chat / support_structured_outputs
    openai_compat.py     Ollama, LM Studio, OpenAI, Gemini (OpenAI-compatible endpoints)
    anthropic.py         Anthropic Messages API
    mock.py              offline rule-based "model" that emits real tool calls
    router.py            task routing (light/heavy), fallback chains, circuit breaker
  app/tools.py           tool registry: uploads, CSP + SDK injection
  app/sdk/cw-sdk.js      bridge SDK injected into every tool (window.CW)
  sample_tools/          kanban.html, brief.html
  config.json            providers + routing profiles
  tests/test_smoke.py    end-to-end WebSocket test (create, human lock, action round-trip)
frontend/                React + Vite + Tailwind + Zustand shell
```

## Run it

**Easiest (Windows):** double-click **`start.bat`** in this folder. The first run installs the Python
packages (and builds the web UI if needed); after that it starts in a few seconds and opens
http://localhost:8000 in your browser. Keep its window open while you use the app; close it to stop.
Use Chrome or Edge for the 🎤 voice button. You need [Python 3.11+](https://www.python.org) (tick
"Add python.exe to PATH") and, only if `frontend/dist` is missing, [Node.js LTS](https://nodejs.org).
For local models, start LM Studio's server and/or Ollama before or after — the model list refreshes.

The same launcher also starts the laptop control server. Its mobile page is at the LAN address printed
in the launcher window (`http://<laptop-IP>:8765/mobile`). The first launch asks you to create the host
account; anyone else taps **Create account** and joins as a user. Keep both devices on the same trusted private Wi-Fi. Closing the launcher window stops both
servers. The control server's owner token is stored in `control_mesh/.env`,
which is excluded from Git. On the first phone connection, allow port 8765 on Private networks if Windows Firewall asks.
Live microphone access in a phone browser requires HTTPS and a certificate trusted by the phone. Over the
private LAN URL, the Voice button opens the phone's own recorder instead and sends the recording when it's
done. Windows must remain awake for the laptop to keep serving requests.

To change the host's username or password, press **C** when `start.bat` offers it at launch, or double-click `change_host_login.bat`.

Manual setup:

```bash
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # macOS/Linux: .venv/bin/pip
cd ../frontend
npm install
npm run build
cd ../backend
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000. For frontend hot reload, run `npm run dev` in `frontend/` as well and
open http://localhost:5173 (Vite proxies `/api` and `/ws` to port 8000).

### Models

Edit `backend/config.json`. API keys come from environment variables, or from a `backend/.env`
file (`ANTHROPIC_API_KEY=...`, `OPENAI_API_KEY=...`, `GEMINI_API_KEY=...`).

| Profile        | light tasks (quick edits)                  | heavy tasks (planning, writing, analysis) |
|----------------|--------------------------------------------|-------------------------------------------|
| `auto`         | ollama → lmstudio → cloud → mock           | anthropic → openai → gemini → local → mock |
| `local-only`   | ollama → lmstudio → mock                   | same                                      |
| `cloud-only`   | anthropic → openai → gemini                | same                                      |
| `offline-demo` | mock                                       | mock                                      |

**Picking a specific model.** The **Model** dropdown in the header lists the routing profiles
above, then every model each provider actually has. LM Studio and Ollama are scanned live
(press ↻ to rescan). Each entry shows whether it's loaded, whether it can see images
(`vision`), and whether it can call tools. A picked model is used for every call, with no
fallback: if it fails, you see the error. Picking an LM Studio model that isn't loaded loads it
through LM Studio's `lms` CLI. By default it unloads other LM Studio models first, so they don't
fight over VRAM (set `lmstudio_unload_others` to `false` in `config.json` to keep them).

A provider is skipped if its API key is missing. It falls through to the next one on a timeout,
an HTTP error, malformed tool-call JSON, or a call to an unknown tool. After a failure it cools
down for 60s (`cooldown_seconds`), so a dead local server doesn't stall every step. You can switch
profiles live from the header.

## How the collaboration works

**State.** Every tool exposes a flat map of `element id → JSON value`. The backend holds the master
copy. Patches are partial maps, and `null` deletes.

**Human priority.** When the human focuses an element it is locked against AI writes. The lock
lasts while it stays focused, plus a 2.5s grace period after the last keystroke or blur. Locked AI
writes are rejected and the rejection is returned to the model as its tool result. The agent sees
the locked ids in its prompt, so it learns to work around them instead of fighting the human.

**Overlapping turns.** Sending a chat message while the agent is working cancels the running turn
and starts a new one that sees both messages. *Stop* cancels the turn outright.

**Transport.**
- WebSocket (backend ⇄ shell): `chat`, `patch`, `sync`, `locks`, `telemetry`, `agent_status`,
  `invoke_action`, `action_result`, `tool_ready`, `human_patch`, `focus`, `load_tool`, `cancel`.
- `postMessage` (shell ⇄ iframe): `ready`, `patch`, `focus`, `action_result` ⇄ `apply`, `action`.
  The shell only accepts messages whose `event.source` is its own iframe's window.

**Sandboxing.** Tools render in `<iframe sandbox="allow-scripts allow-modals" srcdoc=…>`. That gives
them an opaque origin: no cookies, no parent DOM, no same-origin API calls. The injected CSP sets
`connect-src 'none'` (tools can't exfiltrate state over the network). It allows scripts and styles
from jsDelivr, cdnjs and unpkg; set `TOOL_ALLOW_CDNS=0` to block those too. Tool HTML is served
as `text/plain` with `nosniff`, so it can never run at the app's own origin.

## Computer control

**Computer control** in the header (off by default) gives the agent a `computer` tool. It can take
screenshots of your primary monitor and use your mouse and keyboard: click, double/right-click,
move, type, key combos, scroll, wait.

- **On — ask before each action** (recommended): every action shows an approval card in the chat
  with the latest screenshot. For clicks, a red dot marks exactly where it will land. Deny, or
  Stop, and the agent stops.
- **On — no prompts**: actions run immediately. Only use this with a model you trust, on a task
  you're watching.
- **Slow local models don't time out mid-thought:** OpenAI-compatible providers (LM Studio,
  Ollama, …) stream their replies, so `timeout` is how long the model may go *silent* (180s by
  default; this also covers reading the screenshot before it writes anything). `max_time` caps a
  single step (900s). The execution log and status bar show the model's text as it writes.
- **Chains:** in "open Netflix, then click my profile, then …" the first step runs directly and
  only the rest goes to the model. Web pages (Edge, Chrome, web apps) are scanned before the
  browser's own toolbar, so page buttons like Netflix profiles get numbers.
- **Plain "open X" requests skip the model:** "Can you open up Netflix for me?" launches Netflix
  directly, with no model step that could go wrong. Approval rules still apply. Other computer
  requests start with an automatic screenshot. If the model asks you to do something it can do
  itself, it gets one nudge to use its tools.
- **The AI cursor replaces your pointer** while the agent is in control. Your system pointer is
  hidden and the AI cursor follows your mouse; it comes back when the turn ends, on app exit, and
  at server start (`overlay_replaces_cursor: false` keeps your own pointer visible).
- **Opening apps:** `open_app` launches anything by name: Start-menu apps, Store apps, and `.lnk`
  shortcuts on your Desktop, taskbar and Start menu (e.g. "Netflix", "Blender", "Godot").
  `open_url` opens a website.
- **Clicking real buttons:** each screenshot is annotated from Windows UI Automation. Every
  clickable element on the taskbar and in the front window gets a numbered box, and the agent
  clicks "element 16" instead of guessing pixels (`computer_marks` in `config.json`). Apps that
  draw their own UI, like Blender, Godot and games, expose few elements, so there the agent uses
  pixels and keyboard shortcuts.
- **Files:** the `files` tool can list, search, read, create, copy, move/rename, delete and open
  files, but only inside your user folders (Desktop, Documents, Downloads, Pictures, Videos,
  Music; override with `file_roots`). Deletes go to the **Recycle Bin**, and **always ask first,
  even in no-prompts mode**. In ask mode, every change asks; listing and searching don't.
- **You can always see when it's acting** (Windows). From the first approved action until the turn
  ends, an animated aurora glows around the screen edges. A pill at the top says what it's doing
  ("Clicking", "Typing …", "Waiting for your OK"). An **AI cursor** spawns at your mouse and glides
  to each target before the real move or click happens, then ripples on clicks. The overlay is
  click-through and hidden from screen capture, so the model never sees it. Turn it off with
  `computer_overlay: false` in `config.json`.
- **Emergency stop**: move your mouse into the top-left corner of the screen. That aborts the
  current action and turns computer control off.
- **It needs a vision model**, or it's blind. A model without vision gets "[screenshot omitted]"
  instead of the image. Claude, GPT-4o and Gemini can see; locally, pick a model tagged `vision`
  (e.g. a Qwen2.5-VL or Gemma vision build in LM Studio, or `llava` / `qwen2.5vl` in Ollama).
- With a cloud model selected, **screenshots of your screen are sent to that provider**.
- **Guards the app enforces**, whatever the model does:
  - no typing, keys or clicks until the agent has taken a screenshot during the current turn;
  - actions planned in the same reply as a screenshot (before the model saw it) are skipped;
  - coordinates outside the screenshot are rejected, and the model is told the image size.
- **Models whose server ignores `tools`** (LM Studio shows them without "tool use", e.g.
  Qwen2.5-VL) get the tools described in the prompt, and their JSON replies are parsed as calls.
- **Local models are weak at this.** In testing, Gemma 4 E4B, Bonsai 27B and Qwen2.5-VL 7B all
  read the screen correctly. All three mis-aimed at the Windows 10 Start position instead of the
  centered Windows 11 one, and sometimes claimed actions they never took. The optional
  labelled grid (`computer_grid: true`) didn't help, and made Qwen2.5-VL worse, so it's off by
  default. For real tasks, use a cloud vision model (Claude, GPT-4o) and keep "ask" mode on.
- Screenshots are scaled to 1280px wide. Windows display scaling is handled, and clicks map back
  to real screen pixels. `type` sends keystrokes, so non-ASCII text may not type correctly.

## Settings, training, voice, MCP and the AI's own space

- **⚙ Settings**: Speed (Normal/Fast), five border glows (Aurora, Neon pulse, Ocean, Ember, Matrix),
  wake words, Training, MCP servers, and the buttons/tools your AI made.
- **🎓 Train**: the active agent watches you use your computer (only the steps — no video or
  screenshots). Each task, ended by a short pause, becomes a lesson in that agent's memory
  (`backend/data/memories/<agent>/`, e.g. "The user showed me how to find his show on Netflix") and a
  training example in `backend/data/training/<agent>/lessons.jsonl` you can use to fine-tune a model later.
- **Memory** is per agent (plus a Shared folder); agents can also `remember` things themselves.
- **Wake words**: turn them on in Settings and say "Nova, …", "Ledger, …" or "Pixel, …" (Chrome/Edge).
- **MCP servers**: add any stdio MCP server (command + arguments) in Settings; agents get its tools.
- **ai_space/**: buttons and canvas tools your agents create live here, separate from the app's code,
  and show up in the app (✨ AI bar, "Made by your AI" in the tool gallery).
- When you click into a search box for it, it types your search and presses Enter right away; in an app
  like Blender it stays in that app (and knows its keyboard shortcuts) instead of opening others.

## Take over, show it, and it carries on

While the agent is using your computer, just **click or type in another app** to take over: it
pauses (doesn't quit), the hologram says "I'm watching", and your clicks and typing are recorded
as a step-in memory. Let go of the mouse and keyboard for **4 seconds** and it carries on with your
request using what you showed it (the memory is tidied up in the background for next time).
Clicks inside Shared Canvas itself — approving steps, chatting — never count as a takeover.

The **hologram** stays on screen (on the taskbar) the whole time computer control is on, climbs
to the apps it works in, and a **speech bubble** over its head says what it's doing — then its
final answer. **Hover over the hologram** during a task (or while you're showing it something)
and a red **Stop** button appears: click it to stop everything. The emergency stop (mouse into
the top-left corner) still works too.

## Point at it: the arrow tool (Ctrl+S)

While the app runs, **Ctrl+S** anywhere freezes the screen: drag an arrow at what you mean (drag its ends
to adjust it), drag a box around what to send, then type or say what you want. The agent gets the cropped
picture with your arrow on it and does exactly that. Apps don't get Ctrl+S as Save while this is on; turn it
off in Settings. The AI's own Ctrl+S, recording and Train mode still save as normal. The picture is only
ever in memory and is dropped when the turn ends (a cloud model's provider does receive it).

**Live view.** Models read pictures, not video. While the agent uses the computer the app checks the
screen once a second for changes (keeping a tiny brightness fingerprint, never a picture), and if it changed
while the model was thinking, the model gets a fresh screenshot before acting. Screen pictures are dropped
when the turn ends.

**Talking.** Tap the hologram to talk, or type in the box beside it. Saying or typing an agent's name then
"stop" ("Nova, stop", "agent stop") halts it at once; to catch that by voice while it works, turn wake words
on. Tell it what to do next and it carries on knowing what already happened.

## Chats, tools and files for everyone

- **Chats** are saved on the laptop and stay private to each account: general chats plus any folders you make.
- **Tools:** the tool list shows `[HTML Tool]`, `[MCP]` and `[API]` together. Add REST and GraphQL APIs in the
  tool gallery; keys are never shown again and the model never sees them. Pick a tool next to the message box
  so you don't have to name it.
- **Thinking and planning:** choose the thinking level per person, and turn on **Plan first** to edit and approve
  the steps before big tasks. Each person sees the reasoning for their own requests, when the model shares it.
- **Files:** upload, download and have the AI edit images, video and audio, or make apps and games as downloads.
- **Backgrounds:** solid black or white, a gradient builder, or your own image with opacity and blur.
- **Claude spending:** daily and monthly limits in dollars and tokens in Settings.

**Phone users** can use tools, add their own HTML tools, APIs and MCP servers, and have a private canvas and
files. They can't use the computer, the host's files or the host's memories. The host's APIs and HTML tools are
shared unless turned off; the host's MCP servers stay private until shared, since one may be able to control the
PC. A user's own tools never run in the host's turns.

**Several people at once:** cloud models serve everyone at the same time. A local model does one thing at a
time, so the host goes first: a user's request pauses when the host sends one and continues right after.

An MCP server is a program running on this PC under your Windows account. Letting users add them means anyone
who can sign up could run programs here. It's allowed on a home network and off once a public address is set
up; change it in Settings.

## Visual memory (teach it by showing)

Nothing is trained. The agent remembers your demonstrations and reads the relevant ones before it
acts. Open **Memory** in the header.

- **Record demo:** press it and do the task. Each click is saved as *what* you clicked (e.g.
  `Button "Netflix pinned" on the taskbar`, from Windows UI Automation), with a keyframe. Typing
  is grouped and key combos are noted. Press **F9** or Stop to finish. Password fields are never
  recorded. The AI's own clicks and clicks inside Shared Canvas are ignored.
- **Step in & teach:** while the agent is working, this button pauses it and starts recording.
  When you stop, the demo is generalized and the agent resumes your original request using it.
- **Upload video:** your own screen recording (.mp4/.mov/.webm/.mkv/.avi, up to 500 MB) is cut
  into 8 keyframes and described by the selected model. That needs a vision model; otherwise the
  memory is marked *needs a vision model* and you can press **Re-learn** later.
- **Generalizing:** after each demo, the model rewrites it as general steps plus what it
  "applies to". A Netflix demo becomes "opening any app pinned to the taskbar (e.g. Netflix)", so
  it also helps with other apps. With a small local model this can take a few minutes; it runs in
  the background.
- **Folders:** `backend/data/memories/recorded/`, `step-ins/` and `uploaded/`, one folder per
  memory (`memory.json`, `frames/`, and the video for uploads). Deleting a memory moves its folder
  to the Recycle Bin.
- **Recall:** at the start of each turn, the best-matching memories (by keywords, plus
  generalized "any app" ones) go into the agent's prompt as a numbered how-to.

## Agents

**Agents** in the header: each agent has a name, a role/job, a personality, a color, an
optional model of its own, and switches for "may use the computer & files" and "uses visual
memory". The active agent's persona heads the system prompt, and its replies are labelled with
its name. If it has its own model, switching to it selects (and if needed loads) that model.
Three starter agents: **Nova** (apps and websites), **Ledger** (files), **Pixel**
(Blender/Godot). They're stored in `backend/data/agents.json`.

**Call an agent by name:** start a message with its name — "Nova, go to Netflix and open my
profile…" or "Hey Pixel: make a cube" — and the app switches to that agent (and its model), then
gives it the rest of the message. Just the name on its own ("Ledger") switches without a task.

## Writing a tool

A tool is a single `.html` file. The SDK is injected before your scripts and exposes `window.CW`:

```html
<input id="title">
<script>
  const input = document.getElementById("title");
  CW.ready({ name: "Tiny tool", description: "One text field.",
             elements: { title: { type: "string" } },
             actions: { shout: { description: "Uppercase the title" } } },
           { title: "hello" });                                      // initial state
  input.value = CW.state.title;
  input.addEventListener("focus", () => CW.focus("title", true));    // lock against the AI
  input.addEventListener("blur",  () => CW.focus("title", false));
  input.addEventListener("input", () => CW.set("title", input.value));
  CW.onApply(() => { if (document.activeElement !== input) input.value = CW.state.title; });
  CW.onAction("shout", () => { CW.set("title", CW.state.title.toUpperCase()); input.value = CW.state.title; });
</script>
```

The manifest's `description` goes straight into the model's prompt, so describe the element schema
there. Upload the file with **Upload .html** in the header.

## Known MVP limits

- One shared workspace per server and in-memory state (lost on restart). Uploaded tools persist
  in `backend/data/tools/`.
- Locks are per element. Two humans editing the same element is last-write-wins (no CRDT yet).
- Routing is a keyword/length heuristic. A small local classifier model is the natural next step.
- Many local models write tool calls as JSON in the reply text (in fences, `<tool_call>`/`<tools>`
  tags, lists, or back to back) instead of using the `tool_calls` field. The OpenAI-compatible
  adapter recovers any JSON object in the text that names a known tool (`calls_from_text`).
- Local speed depends on VRAM. Qwen2.5-Coder 14B (the default `lmstudio` model, ~9 GB) took about
  90s for a tool-calling step on this machine, hence the 120s timeout. Don't keep an Ollama model
  loaded at the same time (`ollama stop <model>`), or the two compete for the GPU.
- Mistral 7B (the `ollama` default) is fast but often fumbles multi-step tool use.
- `stream_chat` is implemented by every adapter, but the agent loop uses non-streamed tool calls.
  Telemetry provides the live feedback instead.


## Talking, limits, bugs and long tasks

- **Replies stream.** Text appears as the model writes it, on the laptop and the phone. Inline reasoning and tool calls written as text are never shown.
- **Talk mode (🗣).** Speak, hear the reply, keep going, hands-free. On the laptop the mic stays live. A phone on a plain `http://` address must use its recorder, so you tap Voice for each turn; over https it's hands-free as well.
- **Reply tokens.** Users get `BASE_DAILY_LIMIT` (500) reply tokens a day. Only what the AI writes counts, and a reply is cut off at the limit. The host changes any user's limit in Controls; the host isn't limited.
- **Profile picture.** Settings on the laptop, Controls on the phone. Stored per person under `data/people/prefs/`.
- **Bug button (🐞).** Anyone can report; reports are in `data/people/bugs.json`. Nothing runs until the host presses **Fix with AI**, because a report is someone else's writing and the AI can edit files. A user's report needs Computer control set to Ask.
- **Long computer tasks.** Modelled on where agents fail in OSWorld 2.0: working notes that stay in the prompt (`task_notes`), `ask_user` instead of guessing, a checkpoint every 15 steps, a check of the result before finishing, and up to 100 steps.
- **Visual App Builder.** `sample_tools/app_builder.html`: 44 components, backgrounds, button logic and HTML export. Exported apps carry their own runtime, so they work alone or uploaded as a tool.


## Local models without any other app

- **Built-in runner.** The app runs llama.cpp itself (first use downloads it, about 600 MB, hash-checked). Everything lives in `%LOCALAPPDATA%\SharedCanvas`, outside OneDrive. Models already downloaded by LM Studio, Ollama or the Hugging Face cache are used where they are. LM Studio and Ollama still work if they happen to be running, but nothing needs them.
- **📥 Models** (next to the model picker): search Hugging Face, download with resume and checksum, delete, unload.
- **Mini AI** (speculative decoding): a small model guesses ahead, the real model checks the guesses in a batch. Wrong guesses are thrown out, so the reply is still the real model's. Measured on an RTX 3050, tokens a second:

| Model | Kind of reply | Alone | With mini AI |
|---|---|---|---|
| Coder 14B (bigger than the card) | code | 2.4 | 5.5 |
| Coder 14B | edit, repeating code | 2.8 | 6.8 |
| Coder 14B | chat | 2.5 | 2.9 |
| Qwen3.5 4B (fits the card) | code | 27.9 | 20.3 |
| Qwen3.5 4B | edit, repeating code | 28.9 | 44.8 |
| Qwen3.5 4B | chat | 29.4 | 13.5 |

Automatic only turns it on for models too big for the graphics card. It's off for any turn with a picture: the server returns an empty reply otherwise.
- **Speed notes.** A model that fits the graphics card is about ten times faster than one that doesn't. Picture reading only loads once a message has a picture. An idle model unloads after 20 minutes. Battery power probably cuts speed a lot: the 4B model fell from 28 to 10 tokens a second in a run that was on battery.


## Connected computers, the dashboard and commands

- **Devices:** anyone signed in can add a Windows computer (it needs Python). The app gives a one-time link; running the file it downloads starts a small helper that connects out to this server, so nothing on that computer is opened to the network. Its memory, processor and graphics cards show in the Devices card. The host sees every device; a user sees their own and any shared with them.
- **Bigger or faster models:** a device's models appear in the host's model picker, or under "Run my chats on" for a user. A user's chats on a device don't count against their daily tokens. Sharing a device lets others' chats run on it, so that computer could read them. When a user's computer writes the host's replies, the host's computer control turns off for those turns. One model isn't split across computers.
- **Doing things on someone's own device:** on a connected computer the AI gets a `my_device` tool. That computer asks its owner first, the yes lasts 10 minutes, and moving the mouse to the top-left corner stops it. Screen control is never shared. On a phone, a web page can't press things inside other apps: the AI gives a link to tap (`open_on_phone`). Doing more on Android needs the unfinished companion app in `control_mesh/android`.
- **Two graphics cards:** 📥 Models has Automatic, Always use both, and Main card only. Measured on an RTX 3050 + Radeon 740M: too-big model 3.3 → 3.7 tokens a second, a model that fits 34.6 → 8.7, and a mini AI on the 3050 gave 5.5. Both cards plus a mini AI ran out of memory, so choosing both turns the mini AI off.
- **Dashboard:** the small gauges in the header are RAM, CPU and GPU, the odometer counts tokens written, and each temperature is a digital readout in the °C or °F you pick. It only reads the sensors while the window is showing. Windows doesn't report RAM or Radeon temperatures.
- **Commands:** type / in either app. /help, /loop, /memory, /usage, /model, /think, /plan, /tools, /new, /stop, /bug, and /god for the host. /god on sets computer control to run without asking; deleting files still asks.
- **Full screen:** the shortcut opens a window with no browser bars (`open_window.bat`). F11 leaves full screen, Alt+F4 closes it.


## Desktop app, the web, videos, Claude, Android

- **Desktop app:** `app_window.py` opens a real window with its own taskbar button (the Desktop and Start menu shortcuts). Closing it stops the servers. `start.bat` still works for running from a console.
- **The web:** `web_search`, `read_page` and an invisible Edge (`browser`) are offered when a request is about the web. Nothing can reach this computer or the home network through them, and a page's text is marked as information, not instructions. `/headless on` keeps the AI off the screen altogether; desktop apps can't be used that way.
- **Videos:** `/learn <link>` reads the captions, or listens to the sound if there are none. It only saves after `/learn save`. It works from what's said in the video, not from its pictures, and only public videos work.
- **Notebook tool:** sources, cited answers, and a Studio (summary, study guide, FAQ, quiz, timeline, briefing, mind map, spoken overview). Text-based files only; PDFs aren't read yet.
- **Claude:** "Talk to Claude" in either app, by typing or with Talk mode, on the host's Anthropic API key (Sonnet 5.5 for the host, Haiku 5.5 for users). Each user gets 1,000 tokens a day by default, counted on both what they send and what comes back, and the host can change it or turn it off under Users.
- **Android:** `control_mesh/android`, offered at `/device/android.apk`. It connects with the same one-time code. The phone asks in a notification first, and a yes lasts 10 minutes. It needs the accessibility permission, and it can't be on iPhones.
- **Models:** LM Studio and Ollama no longer appear. Models they downloaded are still found and used from their folders, so don't delete those.


## Plans, commands, Blender, pictures and retraining

- **Plans:** big requests get a plan automatically (`/plan on` asks first, `/plan off` turns them off). The AI works through every step and can't finish with steps left unless it's stuck or out of steps, and then it says so. Anyone can add or remove steps while it works, or delete the plan. Plans are in `backend/app/tasks.py`.
- **Continue:** "continue" gets the same tools as the request it continues, and the chat records which tools really ran, so a claim that nothing backs up gets caught.
- **Steps:** `/steps 200`, or Settings. The usual limit is 40, or 100 on the computer, and users can go up to 60.
- **Commands:** `/help`, or Settings → Slash commands, shows them all. `/command add` or `/command ai` make your own. A person's own command is just a saved message, so a user's still counts against their tokens.
- **Blender:** uses the official Blender MCP server from the Blender connector for Claude (`backend/app/blender.py`). It only starts when a request is about Blender, and its tools are only offered then. Opening Blender from here allows online access for that window only, because the add-on won't start without it, and turns the add-on on, which Blender remembers.
- **Pictures and videos:** stable-diffusion.cpp with SD-Turbo (`backend/app/media.py`), downloaded on first use. Videos are morphs between painted frames, not filmed motion. Host only, because it takes the graphics card from the chat model. Attached videos are shown to the AI as a few frames.
- **Retraining:** Hugging Face's public dataset rows, then LoRA training in its own Python 3.11 environment, then conversion to GGUF (`backend/app/training.py`, `train_worker.py`). Nothing a repository ships as code is run. Big files live in `~/SharedCanvasData`.
- **Memory:** `/ram low` gives the model a smaller working memory and unloads it after 3 idle minutes. `/ram free` unloads it now.


## Notebooks, saved tools and reaching it from anywhere

- **Every tool's data stays:** what's made in a tool is saved per tool and per person in `data/people/tool_data`, and survives switching tools and restarting. The built-in tools now start empty.
- **Notebooks:** `backend/app/notebooks.py`. Each notebook has its own file, and only the open one is in memory. A link is read on the server: its name, description, and transcript or text, then a short AI summary. A user's summary counts against their daily tokens.
- **From anywhere:** Settings → "Use it from anywhere" runs a Cloudflare quick tunnel to the phone server (`backend/app/remote.py`). No account or router changes, but the address changes each time it restarts. For a permanent address, set up a named tunnel with `CLOUDFLARE_TUNNEL_TOKEN` and `PUBLIC_URL` in `control_mesh/.env`. Sign-ups through any tunnel are refused unless the host opens them.
- **Thinking off:** the local model is now really told not to think when Thinking is Off. It used to think at length anyway.

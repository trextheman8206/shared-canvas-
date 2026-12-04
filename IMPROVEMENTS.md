# Shared Canvas — improvement gauntlet

One coherent improvement per loop iteration: implement → rebuild → tests → verify in the
browser with the offline mock model → mark done here. Computer control stays off during testing.

Every new canvas tool must be usable by **both** the human (normal UI) and the AI (a clear
manifest `description`, an element schema, and actions), so small local models and cloud models
can drive it through `update_element` / `invoke_action`.

## Backlog (top = next)

1. [x] **AI can open/switch canvas tools** — `open_canvas_tool` function, tool list in the prompt.
2. [x] **Notes tool** — markdown notes with live preview; elements per note; actions: new_note, append, search.
3. [x] **Checklist / todo tool** — items with done/priority/due; actions: add_items, complete, clear_done, sort.
4. [x] **Table / spreadsheet tool** — editable grid with simple formulas (SUM/AVG/MIN/MAX); actions: set_cell, add_row, add_column, sort_by.
5. [x] **Timer / pomodoro tool** — countdowns and a stopwatch the AI can start for you; actions: start, pause, reset, add_timer.
6. [x] **Calculator & unit converter tool** — expression evaluator with history; actions: calculate, convert.
7. [x] **Whiteboard / sketch tool** — shapes, sticky notes and freehand strokes; AI adds shapes/stickies by element; actions: add_sticky, arrange_grid, clear.
8. [x] **Planner / calendar tool** — week view of events; actions: add_event, move_event, list_day.
9. [x] **Tool gallery UI** — a card grid (icon, description, "new") instead of the bare dropdown; per-tool icons in the header.
10. [ ] **Chat polish** — quick-action chips per tool (from manifest `suggestions`), markdown rendering in replies, message timestamps, copy button.
11. [ ] **Tool-specific prompting** — manifest `agent_tips` injected into the system prompt so weak models use each tool correctly.
12. [ ] **JSON / code scratchpad tool** — editor with format/validate; actions: format, set_language.
13. [ ] **Memory frames gallery tool** — browse visual-memory keyframes on the canvas.
14. [ ] **Canvas layout polish** — resizable chat/canvas split, collapsible chat, better empty/loading states, light-mode pass.
15. [ ] **Notes ↔ files** — "save this note to Documents" / "open notes.md as a note": bridge the Notes tool and the files tool.
16. [ ] **Manifest `agent_tips` in the prompt** — Notes already ships tips; wire them in as part of #11.
17. [ ] **Checklist ↔ Kanban** — "turn this checklist into cards" (cross-tool moves the AI can do in one step).
18. [ ] **Due-date reminders** — the Timer tool (#5) could alert when a checklist item is due today.
19. [ ] **Table import/export** — paste CSV/TSV into the Table, "export the table as CSV" via the files tool.
20. [ ] **Table charts** — a quick bar chart of a column under the grid; action `chart_column`.
21. [ ] **Timer → chat notice** — when a timer rings, post "⏰ Tea is done" into the chat (a tool→agent event), so
    you notice it even when the canvas shows another tool.
22. [ ] **Currency conversion** — optional rates table the user can edit (no network from the sandbox), so
    "50 USD in EUR" works in the Calculator.
23. [ ] **Canvas first-paint glitch** — after an AI-triggered tool switch the iframe sometimes paints a moment
    late (seen in browser checks); investigate whether ToolCanvas remounts twice.
24. [ ] **Whiteboard zoom & pan** — wheel to zoom, space-drag to pan, "fit to content"; the fixed 1600×1000
    board gets small on narrow canvases.
25. [ ] **Whiteboard → Kanban/Checklist** — "turn these stickies into checklist items" (pairs with #17).
26. [ ] **Planner extras** — recurring events ("every Monday"), a month view, and checklist items with a due
    date shown as all-day chips (pairs with #18).

## Done log

- **#1 AI opens/switches canvas tools** — new `open_canvas_tool` function (offered to every model) and the
  list of other tools in the system prompt. "Switch to the project brief" / "open the kanban board" work
  directly with no model, and canvas tools win over desktop apps with similar names. Test:
  `tests/test_canvas_switch.py`; verified in the browser with the mock model.
- **#2 Notes tool** (`sample_tools/notes.html`) — note list with search and pinning, markdown editor + safe
  live preview (headings, lists, checkboxes, code, quotes, links), Write/Split/Read views that stack on
  narrow canvases. AI elements `note:<slug>` + `active`; actions `new_note`, `append`, `search`. The mock model
  understands notes commands and its kanban rules no longer leak into other tools. Test:
  `tests/test_tools_catalog.py`; verified in the browser: open notes → AI wrote "Groceries" → appended.
- **#3 Checklist tool** (`sample_tools/checklist.html`) — progress bar, add (paste many lines at once),
  checkbox, inline edit, priority chips, due dates (overdue in red), All/Active/Done filter, sorting,
  clear completed. AI elements `item:<slug>` + `title`; actions `add_items`, `complete` (fuzzy text match),
  `clear_done`, `sort`. Fixed along the way: in a chain ("open the checklist, then add …") the remaining step
  now reaches the model as a plain request, which tiny models can parse. Tests extended
  (`test_tools_catalog.py`, chain case in `test_canvas_switch.py`); verified in the browser end to end.
- **#4 Table tool** (`sample_tools/table.html`) — spreadsheet grid with formula bar, keyboard navigation and
  in-cell editing; a safe formula parser (no eval) with + − × ÷ ^, ranges, SUM/AVERAGE/MIN/MAX/COUNT/ROUND/ABS
  and clear errors (#DIV/0, #NAME, #CYCLE …). AI elements `cell:B3` (raw text or `=formula`) + `cols`/`rows`/`title`;
  actions `set_cell`, `fill`, `add_row`, `add_column`, `sort_by` (sort keeps total rows in place and rewrites
  same-row refs). New `tests/test_tool_scripts.py` runs tool scripts in Node (20 formula/action checks); mock
  rules + catalog tests; verified in the browser: "open the table, then set B2 to 50", "sort by Total descending".
- **#5 Timers tool** (`sample_tools/timer.html`) — countdowns, stopwatches and pomodoro (25/5, auto-switching
  focus/break and counting rounds) as cards with a progress dial, Start/Pause/Reset/+1 min, presets and a chime
  when time is up. Time-based state (`started_at` + `elapsed`), so every client and the AI agree on the time
  left without streaming ticks. Actions `add_timer` (reads "10m", "1h30m", "90s", "25:00"), `start`, `pause`,
  `reset`, `list`. Node harness with a fake clock (22 checks), mock rules + catalog tests; verified in the
  browser: "open the timers, then set a 10 minute pasta timer", "start a pomodoro", "how long is left?".
- **#6 Calculator & unit converter** (`sample_tools/calculator.html`) — keypad + typed input with live
  preview, a safe evaluator (no eval: + − × ÷ ^, %, "15% of 80", implicit ×, pi/e, sqrt/round/log/trig/min/max),
  a unit converter (length, mass, volume, time, data, speed, area, temperature, with plain-English aliases) and a
  shared clickable history. Typing "10 km in miles" on the keypad converts too. Actions `calculate`, `convert`,
  `clear_history` return an `answer` string; the mock model now reads any tool's `answer` back, so it
  replies "15% of 80 = 12". Node harness (36 checks), mock rules + catalog tests; verified in the browser.
- **#7 Whiteboard** (`sample_tools/whiteboard.html`) — SVG board with sticky notes (6 colours, double-click to
  edit), boxes, ellipses, arrows that connect notes and follow them when moved, freehand pen, eraser (also
  removes attached arrows), Tidy up and Clear; keyboard shortcuts V/S/R/O/A/P/E; works in light and dark mode.
  AI elements `sticky:*`, `shape:*`, `stroke:*`; actions `add_sticky` (finds free, non-overlapping spots),
  `connect` (finds notes by text), `add_shape`, `arrange_grid`, `clear`, `list`. Fixed during the browser
  check: arrows were invisible in dark mode. Node harness (12 checks), mock rules + catalog tests.
- **#8 Planner** (`sample_tools/planner.html`) — Mon–Sun week view (7am–10pm) with an all-day row, today
  highlight, a live "now" line, overlapping events side by side, click-a-slot to add, drag to move (15-min
  snap), a popover editor (title, date, times, colour, delete) and week navigation. AI elements `event:*` +
  `week`; the manifest states today's date. Actions `add_event`, `move_event` (keeps the length),
  `delete_event`, `list_day`, `show_week` understand "tomorrow", "next wednesday", "Nov 3", "3pm", "noon",
  durations, and reply with a readable answer. Node harness with a pinned date (34 checks), mock rules +
  catalog tests; verified in the browser.
- **#9 Tool gallery** (`frontend/src/components/ToolGallery.jsx`) — the header's tool dropdown and Upload button
  became one "📅 Planner ▾" button that opens a searchable card gallery (icon, name, description, OPEN badge,
  Enter opens the first match, a "Your tools" section and an upload card). Tools declare
  `<meta name="cw-icon">` / `<meta name="description">`; the registry falls back to the manifest's first
  sentence and 🧩. Catalog test checks every built-in tool has both; verified in the browser.

**Loop paused here at the user's request (2026-10-28) so they can test.** Next up: #10 Chat polish.

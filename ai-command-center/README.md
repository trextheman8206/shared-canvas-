# AI Command Center

One personal command center for every AI chat site you use: Gemini, Copilot, Claude, Venice,
HuggingChat, Perplexity, Chai, Character.AI and your own (Open WebUI, Ollama front-ends,
intranet tools), in one Arc/Discord-style desktop window.

It's a browser built for AI chat sites. It isn't an API wrapper, a scraper or a chatbot. You sign
in on each site yourself; the app never reads your chats, never sees your passwords and never
sends a prompt for you.

Design: [docs/stage-1-architecture.md](docs/stage-1-architecture.md).

## Run it

Needs Node 22+ (tested with Node 24) on Windows. macOS/Linux builds are Phase 2.

```powershell
npm install
npm run app
```

`npm run app` builds the UI and the Electron main process, then opens the app. Data lives in
`%APPDATA%\AI Command Center` (SQLite database `acc.sqlite`, sign-in partitions, snapshots).

## Test it

```powershell
npm test          # unit tests (shortcuts, preflight, templates, fallback engine, memory policy)
npm run typecheck
npm run build
npm run e2e       # drives the real app in a hidden window against a local fixture site
```

The end-to-end test opens nothing on screen. It checks: sessions open as native views over the
right rectangle, two profiles get separate cookie jars, split view, the palette's
snapshot-swap, reserved shortcuts while a page has focus, prompt paste (without Enter),
hibernate/wake, the memory guard, the fallback cards (including auto-retry when a local server
comes up), notes saved against a chat, and that everything survives a restart. Screenshots land
in `tests/e2e/out/`.

## Layout

```
packages/contracts   shared types, IPC contract, shortcut table, provider catalog,
                     pure logic (preflight classification, fallback engine, templates)
apps/desktop         Electron main: SQLite (better-sqlite3 + Drizzle, FTS5), ViewManager
                     (WebContentsView per tab), Memory Guard, popups/permissions, preflight, IPC
apps/shell           Next.js (static export) UI: Zustand store, feature-sliced
                     core / features / entities / widgets / shared
tests/e2e            hidden-window Playwright smoke test
```

## What's in Stage 2

- **Shell:** top bar (session switcher, nav, URL pill, split, profile badge, palette), Discord-style
  space rail, Arc-style sidebar (tabs, pinned chats, drag to reorder), split view with a
  draggable divider, right drawer, command palette (Ctrl+K), full keyboard map.
- **Provider registry:** 8 built-ins plus custom providers, preflight on add, per-provider
  "open in app / outside" and paste-mode overrides, enable/disable.
- **Tab manager:** profiles with isolated cookie partitions (optional per-tab isolation),
  spaces, open/close/reopen, pin chats, keep-awake, and hibernation: background → hibernated
  with snapshots, plus idle / live-count / memory-budget rules.
- **Preflight & fallback:** header classification (XFO, CSP frame-ancestors, bot challenges),
  reachability, and a card for every failure (external, sign-in refused, load failed with
  auto-retry for local servers, crashed), so there's never a blank pane.
- **Drawer:** prompt composer with `{{variables}}`, templates, per-space drafts, paste into one or
  both panes, copy, stage, automatic local history; context notes in Markdown per chat / space /
  global. Also a Prompt Library page, a Notes page and a Settings page.

## Not yet (Stage 3 and Phase 2)

Saved clips UI (the table exists), global full-text search UI (the FTS5 index already fills),
favorites grid, folders, shortcut rebinding, JSON/Markdown export and backup, an installer with
Electron fuses, the web build with the companion extension, and the Tauri adapter.

## Stage 2 notes and changes from the design

- npm workspaces instead of pnpm (pnpm isn't installed here; nothing depends on it).
- better-sqlite3 13 ships a Node-API binary that works in Electron as-is, so there's no native
  rebuild step.
- Electron 45's clipboard API is async (W3C-style); prompt paste saves and restores the
  clipboard with it.
- Bounds sync uses an animation frame with a 50 ms timer fallback, because Chromium may not run
  frames for a hidden or fully covered window.
- Chromium fires `did-finish-load` for its own error pages, so a failed load only counts as
  recovered after a clean loading cycle.
- Next.js build telemetry is turned off by `apps/shell/scripts/next.mjs`.
- Still unverified (spikes S1–S4 in the design doc): real sign-in for each provider,
  especially Google, and paste into each provider's real editor. Those need your accounts.

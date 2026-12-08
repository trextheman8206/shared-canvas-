# AI Command Center

One personal command center for every AI chat site you use: Gemini, Copilot, Claude, Venice,
HuggingChat, Perplexity, Chai, Character.AI and your own (Open WebUI, Ollama front-ends,
intranet tools), in one Arc/Discord-style desktop window.

It's a browser built for AI chat sites. It isn't an API wrapper, a scraper or a chatbot. You sign
in on each site yourself; the app never reads your chats, never sees your passwords and never
sends a prompt for you.

Design: [docs/stage-1-architecture.md](docs/stage-1-architecture.md).

There are two ways to run it:
- **AI Command Center Browser** ([apps/browser](apps/browser/README.md)): a real Chromium browser
  with AI Command Center built in as a side panel and new-tab page. Google sign-in and passkeys
  work there, because it's a real browser.
- **The desktop app** (the rest of this README): an Electron window with spaces, split view and
  hibernation. Google refuses its sign-in in apps like this.

## Run it

Needs Node 22+ (tested with Node 24) on Windows. macOS/Linux builds are Phase 2.

```powershell
npm install
npm run app
```

`npm run app` builds the UI and the Electron main process, then opens the app. Data lives in
`%APPDATA%\AI Command Center` (SQLite database `acc.sqlite`, sign-in partitions, snapshots).

## Build the installer

```powershell
npm run dist
```

This writes `apps/desktop/release/AI-Command-Center-Setup-<version>.exe`: an NSIS installer for the
current user (no admin needed). It lets you pick the folder and adds Start menu and desktop
shortcuts. Uninstalling keeps your data. The installer isn't code-signed, so Windows SmartScreen
asks first: choose **More info → Run anyway**.

The app is locked down with Electron fuses. It can't be run as plain Node (`ELECTRON_RUN_AS_NODE`),
it ignores `NODE_OPTIONS` and `--inspect`, and it loads only its own `app.asar`, which it checks
against a hash built into the exe. Cookies are encrypted on disk with Windows DPAPI. The installed
app also ignores the developer switches (`ACC_SHELL_URL`, `ACC_SHELL_DIR`, `ACC_TEST`).

## Google sign-in and passkeys

Every AI, Gemini included, opens inside the app: the app is its own Chromium-based browser.
Google, though, refuses its sign-in in browsers built into apps (Electron included). It does this
on purpose, as an anti-phishing rule, and the app doesn't disguise itself to get around it. So:

- Sites that offer **Continue with email** (Perplexity, Claude, Character.AI, Venice) sign in fine
  inside the app that way.
- If Windows Security asks for a passkey that isn't on this PC, press Cancel and choose
  **Try another way** on the site.
- If Google refuses, the card explains this and offers **Sign in another way**.

**Optional:** an AI can run in a real browser window instead, but only if you pick it. That's a
chromeless Chrome, Edge or Brave window, and each app profile gets its own data folder under
`%APPDATA%\AI Command Center\browser-profiles\`.
- Pick it from the refused-sign-in card, or in Settings → Providers → *In a … window*.
- The window button in a pane's header opens a site that way once.
- The composer copies prompts for such AIs, since it can't paste into another app's window.

## Test it

```powershell
npm test               # unit tests (shortcuts, preflight, templates, fallback engine, memory policy,
                       # folders, favorites, clips, search, export/import, backup rotation)
npm run typecheck
npm run build
npm run e2e            # drives the real app in a hidden window against a local fixture site
npm run e2e:packaged   # after `npm run dist`: checks the packaged app and its fuses, hidden
```

Neither end-to-end test opens anything on screen.

`npm run e2e` checks:
- sessions open as native views over the right rectangle
- two profiles get separate cookie jars
- split view, and the palette's snapshot swap
- reserved shortcuts still work while a page has focus
- prompt paste (without Enter)
- hibernate/wake and the memory guard
- the fallback cards, including auto-retry when a local server comes up
- notes saved against a chat
- clips taken from a page as Markdown, with the clipboard put back
- global search
- folders and favorites, plus keyboard moves in the tab tree
- shortcut rebinding, conflicts and handing a key to the page
- export, import, backup and restore
- a refused sign-in moving that AI to a browser window, and the composer copying for it (the
  test records the browser launch instead of starting one)
- everything survives a restart

`npm run e2e:packaged` starts the built exe over Chromium's DevTools port. It checks what's inside
the package, the fuse settings, a fresh start from the asar and opening an AI page. It also checks
that `NODE_OPTIONS`, `ELECTRON_RUN_AS_NODE` and a tampered `app.asar` are all refused, and that
Gemini opens inside the app. A hidden app never starts a real browser.

Screenshots land in `tests/e2e/out/`.

## Layout

```
packages/contracts   shared types, IPC contract, shortcut table and rebinding rules, provider
                     catalog, pure logic (preflight classification, fallback engine, templates)
apps/desktop         Electron main: SQLite (better-sqlite3 + Drizzle, FTS5), ViewManager
                     (WebContentsView per tab), Memory Guard, popups/permissions, preflight,
                     export/import/backup (data.ts), IPC; electron-builder config in package.json
apps/shell           Next.js (static export) UI: Zustand store, feature-sliced
                     core / features / entities / widgets / shared
tests/e2e            hidden-window Playwright smoke tests (dev build and packaged app)
```

## What's in Stage 3

- **Clips:** select text on an AI page, then right-click → *Save selection to Clips*, or press
  Ctrl+Shift+S. Formatting such as bold, lists, tables and code blocks is kept as Markdown, and
  your clipboard is put back afterwards. The Clips tab in the drawer (Ctrl+Shift+3) has a filter
  box, tags, notes and stars. From a clip you can copy it, send it to the composer or jump back to
  the chat it came from.
- **Search everything:** Ctrl+Shift+F searches notes, clips, prompts, prompt history, pinned chats
  and open tabs, with the matches highlighted. You can also start it from the normal palette.
- **Favorites and folders:** a favorites grid at the top of the sidebar, starred from a tab or a
  pinned chat. Folders can be dragged, renamed and collapsed, and you can drag tabs between them.
  Alt+1…9 counts only the tabs you can see.
- **Shortcut editor (Settings):** rebind, turn off or reset any shortcut. Taking a key that
  another shortcut uses asks first. *AI pages get it* hands a key such as Ctrl+K to the site
  itself; Ctrl+Shift+K always stays with the app.
- **Your data (Settings):**
  - Export everything as JSON, or notes, clips and prompts as Markdown files.
  - Import a JSON export: it merges by id, and the newer copy of an item wins.
  - One-click backup of the database, plus an automatic daily backup once you choose a folder.
    It keeps the newest copy per day for 7 days by default.
  - Restore shows what's in the backup and asks first. It saves a safety copy, then restarts the
    app.
  - Sign-ins, cookies and page snapshots are never exported.
- **Accessibility:** the sidebar is an ARIA tree. One tab stop gets you in; then the arrow keys,
  Home/End, Enter, F2 (rename) and Delete work.
- **Installer:** the NSIS build with Electron fuses described above.

## Not yet (Phase 2)

The web build with the companion extension, the Tauri adapter, macOS/Linux builds, code signing
and auto-update.

## Notes and changes from the design

Stage 3:
- *AI pages get it* applies to all AI pages at once, not to one provider at a time.
- A JSON import brings back your workspace, notes, clips and prompts, but not settings. Settings
  hold things that belong to one machine, such as the backup folder.
- Backups are plain SQLite copies named `acc-YYYYMMDD-HHmmss.sqlite`. Pruning only touches files
  with that name.
- Restore never takes a file path from the UI. Main opens the file dialog, checks the backup
  (`quick_check`, schema version) and hands the UI a one-time token.
- The safety copy goes to `%APPDATA%\AI Command Center\backups\before-restore-*.sqlite`.
- electron-builder needs an exact Electron version, so `electron` is pinned (45.6.1). Only
  better-sqlite3 ships in `node_modules`; everything else is bundled by esbuild.

Stage 2:
- npm workspaces instead of pnpm (pnpm isn't installed here; nothing depends on it).
- better-sqlite3 13 ships a Node-API binary that works in Electron as-is, so there's no native
  rebuild step.
- Electron 45's clipboard API is async (W3C-style); prompt paste and clips save and restore the
  clipboard with it.
- Bounds sync uses an animation frame with a 50 ms timer fallback, because Chromium may not run
  frames for a hidden or fully covered window.
- Chromium fires `did-finish-load` for its own error pages, so a failed load only counts as
  recovered after a clean loading cycle.
- Next.js build telemetry is turned off by `apps/shell/scripts/next.mjs`.
- Still unverified (spikes S1–S4 in the design doc): real sign-in for each provider,
  especially Google, and paste into each provider's real editor. Those need your accounts.

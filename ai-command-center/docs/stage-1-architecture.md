# AI Command Center — Stage 1: Architecture & Design

**Status:** Draft for approval · 2026-12-07
**Recommended runtime:** Option A, Electron (`WebContentsView` + `session.fromPartition('persist:…')`)
**Recommended storage:** SQLite (better-sqlite3 + Drizzle) in the Electron main process

> One personal command center for every AI I use. It's a browser built for AI chat sites, not an
> API aggregator, not a chatbot wrapper, and not a scraper.

---

## 0. Decisions at a glance

| Topic | Decision | Why (one line) |
|---|---|---|
| Runtime | **Electron**, Windows first, `IViewHostAdapter` keeps Tauri/Web open | Only option where all eight providers load as real, first-party, cookie-isolated pages today |
| Embedding | Provider sites are **top-level `WebContentsView`s**, never iframes (desktop) | XFO / `frame-ancestors` only restrict framing; a top-level view isn't framed |
| Profiles | One persistent partition **per profile** (`persist:acc-<profileId>`), optional per-tab isolation | Behaves like a browser profile: SSO is shared inside a profile and sealed between profiles |
| Data | SQLite in main (single writer), FTS5 search, typed IPC to the UI | Transactions, migrations, ranked full-text search, one-file backup |
| UI | Next.js App Router **static export** served from `app://shell`, FSD layers, Zustand | No Next server at runtime; same UI can later run as the web build |
| Provider pages | **Zero injection**: no preload, no scripts, no CSS, no DOM reads | Keeps us a browser, not an automation tool |
| Prompt dispatch | Focus the pane and **paste**. Never presses Enter, never uses selectors | User-driven input only |
| Memory | 3-state lifecycle (active / background / hibernated) + LRU/idle/budget guard | 16 live AI tabs would cost several GB |

---

## 1. Feasibility analysis (honest version)

### 1.1 Why a normal web app can't do this

1. **Framing is refused.** The major providers send `X-Frame-Options: DENY|SAMEORIGIN` and/or
   `Content-Security-Policy: frame-ancestors 'self' …`. The browser won't render them inside
   another site's iframe. (Assume blocked; the preflight checks each provider.)
2. **Even a frameable site wouldn't be logged in.** Chromium treats cookies without a `SameSite`
   attribute as `Lax`, and `Lax`/`Strict` session cookies are **not sent** in cross-site iframes.
   Safari and Firefox block third-party cookies by default. Chrome partitions iframe storage
   (localStorage, IndexedDB) by top-level site (since Chrome 115). Result: the iframe either shows a
   logged-out page or can't keep a login.
3. **Failures are invisible.** An iframe blocked by XFO/CSP still fires `load`, and cross-origin
   you can't inspect it. That's why web mode *must* use a server-side header preflight, and why
   "never show a broken white iframe" needs a classifier, not a timeout.
4. **No cross-origin DOM access.** In a normal browser there is no legitimate way to read a
   provider's chat, and we don't want one.

**Conclusion:** in Option B nearly every built-in provider ends up on a launcher card. That's still
useful (tab orchestration, notes, prompts), but it isn't the product described. Option A fixes the
core problem: each provider is a **top-level browsing context** in a real Chromium engine, with
first-party cookies in its own persistent partition.

### 1.2 Runtime comparison

| Criterion | Electron (A) | Tauri 2 (A) | Web + MV3 extension (B) |
|---|---|---|---|
| Embed the eight providers | ✅ top-level `WebContentsView`s | ✅ child webviews, but the multi-webview API is still behind the `unstable` feature | ❌ mostly launcher cards |
| Per-profile cookie isolation | ✅ `session.fromPartition('persist:x')`, mature | ⚠️ platform-specific (WebView2 data folders/profiles, WKWebsiteDataStore ids on macOS 14+, WebKitGTK) | ✅ via browser profiles; the app can't drive them |
| Engine consistency | ✅ same Chromium everywhere, the engine these sites test against | ⚠️ WebKit on macOS/Linux: heavier SPAs and bot checks behave differently | ✅ the user's own browser |
| Node-side work (SQLite, preflight) | ✅ in main | ✅ in Rust | ⚠️ needs a local Next server |
| Footprint | ⚠️ ~100+ MB install; one extra Chromium browser process | ✅ small binary; WebView2 is shared on Windows | ✅ none beyond the browser |
| ToS posture | ✅ acts as a browser | ✅ same | ✅✅ it *is* the browser |

**Recommendation: Electron.** Tauri would fit your Rust background from the Shared Canvas app, and it
could work Windows-only on WebView2. But multi-webview is still unstable, and isolation differs by OS.
The `IViewHostAdapter` boundary (§2.3) means a Tauri adapter can be added later without touching the UI.

**Next.js inside Electron:** the UI is built with `output: 'export'` and served from a privileged
`app://` scheme (`standard: true, secure: true, supportFetchAPI: true`). Nothing at runtime needs a
Next server. That means no route handlers, server actions or middleware in shell code, and
`images.unoptimized: true`. Dev mode uses `next dev` on localhost. The same app can run with
`next start` for the Phase 2 web build, where `/api/preflight` exists as a route handler.

### 1.3 Authentication realities

| Issue | Impact | Stance |
|---|---|---|
| **Google embedded-browser policy** | Google may refuse sign-in in embedded frameworks ("This browser or app may not be secure"). This hits Gemini and every *Continue with Google* button (Claude, Perplexity, Character.AI…). | **No evasion**: no fingerprint spoofing, no stealth automation, no importing cookies from other browsers. We detect the refusal (`authBlockedPatterns`), mark the session `authRestricted` and offer: another sign-in method (email, Microsoft, Apple, passkey) or the system browser. Gemini is the highest-risk provider → **Spike S1**. |
| User-Agent | Electron's default UA adds `Electron/x.y` and the app name. Some sites sniff those and degrade. | Set `app.userAgentFallback` to the same string **without those two tokens** (still the true Chromium version). This is a compatibility fix, not an attempt to defeat sign-in checks. It's a gray area for Google sign-in, so a Settings toggle "Show Electron in UA" restores the default. |
| OAuth/SSO popups | If a login popup opens in the wrong cookie jar, the login is lost. | `PopupPolicy` lets allowlisted auth hosts open as child windows **in the same partition**. |
| Magic links / email codes | The link in your email opens in your default browser, not the profile. | "Open URL in this session" (`Ctrl+L`): paste the magic link and it opens inside the profile. Codes work unchanged. |
| Passkeys / WebAuthn | On Windows, Chromium hands WebAuthn to the OS Windows Hello dialog. | Expected to work; verify in S1. Other OSes are checked in Phase 2. |
| Bot challenges (Turnstile, hCaptcha) | It's real Chromium, so challenges usually pass. | The user solves any challenge. We never automate one. |
| Cookies at rest | Partition cookies live on disk. | Enable the `EnableCookieEncryption` fuse (DPAPI on Windows, Keychain on macOS), the same protection Chrome gives. |

### 1.4 Memory footprint

Estimates, to be measured in **S3**:

* Shell overhead (browser + GPU + network service + shell renderer): **~250–400 MB**.
* Each provider page: **~200–500 MB** in its own renderer process (site isolation). It grows with
  long chats: code highlighting, images, artifacts.
* Worst case, 8 providers × 2 profiles all live: **16 renderers ≈ 3–8 GB**. That's not workable on a
  16 GB laptop running other things.

So the Memory Guard (§2.5) is a core feature. The defaults are ≤ 4 live views, idle-hibernate after
15 min and a 2.5 GB budget, all configurable.

### 1.5 ToS & legal boundaries

| We do | We don't |
|---|---|
| Load each provider's own site, unmodified, top-level, as a browser does | Inject scripts or CSS, or attach a preload to provider pages |
| Store the **URL, title and favicon** the engine reports (like browser history) | Read, scrape, sync or index chat transcripts |
| Save text the **user selected** and chose to clip (Chromium hands us `selectionText` or a user-triggered copy) | Select text for the user, or read the DOM |
| Paste the user's own prompt into the focused field when the user asks | Press Enter, auto-submit, loop, schedule, or target elements by selector |
| Let users sign in with their own accounts in isolated profiles | See, store or proxy passwords or tokens; share accounts; offer multi-account farming |
| Show each provider's runtime favicon and name to identify it | Bundle provider logos or imply endorsement (an About-page disclaimer ships) |

**Residual risk:** some provider terms forbid access by "automated means" or "unauthorized
interfaces." A user-driven browser is how these sites are meant to be used, but this isn't legal
advice, and each user is responsible for each provider's terms. Paste-dispatch is the feature
closest to that line. It runs only on an explicit user action, and it can be turned off per provider
(`dispatchMode: 'disabled'`).

### 1.6 Spikes to run first in Stage 2

| # | Question | Output |
|---|---|---|
| S1 | Which sign-in methods work in Electron on Windows for each of the 8 providers (email, Google, Microsoft, passkey)? | Seed values for `authRestricted` / `authBlockedPatterns` / `authPopupHosts` |
| S2 | Does `paste()` or `insertText()` work in each provider's composer (textarea / ProseMirror / Lexical)? Check newlines, a 20k-character prompt, focus | `dispatchMode` per provider; verified `promptUrlTemplate`s (none are seeded until verified) |
| S3 | RAM per provider after load and after a long chat; hibernate/wake times | Defaults for `maxLiveViews` and `memoryBudgetMB` |
| S4 | Overlay snapshot swap (§2.4): latency and flicker at 100/125/150% DPI | Go/no-go on the swap approach |

Chai is mainly a mobile app. Its web URL and embeddability are confirmed in S1, and until then it's
seeded as `external`.

---

## 2. System architecture

### 2.1 Processes and trust zones

```
+---------------------------- Electron MAIN process (Node) -----------------------------+
|  AppBootstrap . WindowManager . ViewManager . MemoryGuard . SnapshotStore             |
|  PopupPolicy . PermissionPolicy . InputRouter . ContextMenu/Clipper . TextDispatch    |
|  Preflight . DB (better-sqlite3 + Drizzle + FTS5) . Repositories . Backup/Export      |
|  IPC Router (zod-validated, sender-checked)                                           |
+-----------^---------------------------------^-----------------------------------------+
            | typed IPC via contextBridge     | webContents API only (no IPC, no preload)
+-----------+------------+   +----------------+-----------+   +---------------------------+
| SHELL renderer         |   | Provider view: Claude      |   | Provider view: Gemini     |
| app://shell            |   | WebContentsView            |   | WebContentsView           |
| Next static export,    |   | partition persist:acc-WORK |   | partition persist:acc-PER |
| React, Zustand, shadcn |   | sandbox, no preload        |   | sandbox, no preload       |
+------------------------+   +----------------------------+   +---------------------------+
   ZONE 2: trusted code,         ZONE 3: untrusted third-party content.
   untrusted input               It can't reach IPC or Node and can't see other partitions.
```

* **Zone 1, main:** owns the windows, every `WebContentsView`, the database and every policy.
  It's the only writer.
* **Zone 2, shell renderer:** our UI. It reaches main only through the typed `window.acc` bridge, and
  main validates both the payload (zod) and the sender origin (`app://shell`).
* **Zone 3, provider views:** each one is treated like a tab in a hardened browser.

**Window composition.** The `BrowserWindow`'s own webContents is the shell UI and fills the window. Provider `WebContentsView`s are added to `win.contentView` and positioned over the shell's
**stage slots** (`pane-0`, `pane-1`). Native views always paint **above** HTML, which leads to the
overlay problem in §2.4.

### 2.2 Module responsibilities (main)

| Module | Responsibility |
|---|---|
| `ViewManager` | Map of `tabId → ManagedView { view, partition, slot, state, lastVisibleAt, lastInputAt }`; attaches views to slots, sets bounds and z-order |
| `MemoryGuard` | Idle / count / budget policies; samples `app.getAppMetrics()` and matches `webContents.getOSProcessId()` |
| `SnapshotStore` | `capturePage()` → downscaled JPEG in `userData/snapshots/<tabId>.jpg`, served via `acc-snapshot://` |
| `PopupPolicy` | `setWindowOpenHandler` + `will-navigate`: auth popups in-session, provider links as tabs, everything else to the system browser |
| `PermissionPolicy` | Per-session `setPermissionRequestHandler`/`setPermissionCheckHandler`; grants stored per (profile, origin) |
| `InputRouter` | `before-input-event` on every provider webContents: reserved shortcuts are blocked from the page and forwarded to the shell |
| `ContextMenu/Clipper` | Native context menu (`context-menu` event): Save selection to Clips, link actions, spelling |
| `TextDispatch` | Focus + paste (clipboard saved and restored) or `insertText` |
| `Preflight` | Header classification (§2.6) |
| `Partitions` | profile → partition; `clearStorageData()` + folder removal when a profile is deleted |
| `DB` / `Repositories` | Migrations, seed, CRUD, FTS, backup, export |
| `IpcRouter` | Typed handlers; zod validation; sender check; emits `db.changed` and `view.event` |

### 2.3 `IViewHostAdapter` (the runtime boundary)

The UI only knows this interface. Implementations:

* `ElectronViewHost`: renderer-side, a thin wrapper over `window.acc.view.*`; the real work is in
  main's `ViewManager`.
* `IframeViewHost`: web mode (Phase 2). It renders into the DOM, and `/api/preflight` handles the checks.
* `TauriViewHost`: future.

```ts
// packages/contracts/src/view-host.ts
import type { ID, PreflightResult } from './domain';

export type SlotId = 'pane-0' | 'pane-1';
export interface Rect { x: number; y: number; width: number; height: number } // CSS px == DIP at shell zoom 1

export interface ViewSpec {
  tabId: ID;
  /** Initial/override URL. Main re-reads tab → profile → partition from the DB; the UI never picks a partition. */
  url: string;
}

export type ViewLifecycle = 'active' | 'background' | 'hibernated';
export type InsertMode = 'paste' | 'insertText';
export interface InsertResult { ok: boolean; mode: InsertMode; reason?: 'no-view' | 'disabled' | 'not-focusable' }

export interface HostCapabilities {
  runtime: 'electron' | 'tauri' | 'web';
  /** 'native-overlay': views are native layers positioned over slot rects. 'dom': the slot renders the view itself (iframe). */
  renderMode: 'native-overlay' | 'dom';
  nativeTopLevel: boolean;      // ignores XFO/frame-ancestors (true for Electron/Tauri)
  sessionPartitions: boolean;   // real per-profile cookie jars
  snapshots: boolean;
  textInsertion: boolean;
  selectionClipping: boolean;
  memoryMetrics: boolean;
  preflight: 'main-process' | 'server-route' | 'none';
}

export type ViewEvent =
  | { type: 'navigated'; tabId: ID; url: string; inPage: boolean; httpStatus: number | null }
  | { type: 'title'; tabId: ID; title: string }
  | { type: 'favicon'; tabId: ID; url: string }
  | { type: 'loading'; tabId: ID; loading: boolean }
  | { type: 'history'; tabId: ID; canGoBack: boolean; canGoForward: boolean }
  | { type: 'load-failed'; tabId: ID; code: number; description: string; url: string }
  | { type: 'crashed'; tabId: ID; reason: string }
  | { type: 'responsiveness'; tabId: ID; responsive: boolean }
  | { type: 'auth-blocked'; tabId: ID; url: string }
  | { type: 'lifecycle'; tabId: ID; state: ViewLifecycle; snapshotUrl: string | null }
  | { type: 'clip-request'; tabId: ID; text: string; html: string | null; url: string; title: string }
  | { type: 'shortcut'; tabId: ID | null; actionId: string }
  | { type: 'user-input'; tabId: ID; at: number }                       // throttled to 1 per 10 s
  | { type: 'memory'; samples: Array<{ tabId: ID; workingSetMB: number }> }
  | { type: 'popup'; tabId: ID; url: string; outcome: 'child-window' | 'new-tab' | 'external' | 'denied' };

export interface IViewHostAdapter {
  readonly capabilities: HostCapabilities;

  /** Create the view if missing, or wake it if hibernated. Idempotent. */
  ensureView(spec: ViewSpec): Promise<void>;
  /** Attach a tab to a slot (detaching whatever was there → background). */
  showInSlot(tabId: ID, slot: SlotId, bounds: Rect): Promise<void>;
  /** High-frequency and fire-and-forget; coalesced to one call per animation frame by the caller. */
  setSlotBounds(slot: SlotId, bounds: Rect): void;
  clearSlot(slot: SlotId): void;
  setLifecycle(tabId: ID, state: Exclude<ViewLifecycle, 'active'>): Promise<void>;
  destroyView(tabId: ID): Promise<void>;

  navigate(tabId: ID, url: string): Promise<void>;
  history(tabId: ID, action: 'back' | 'forward' | 'reload' | 'hard-reload' | 'stop'): void;
  setZoom(tabId: ID, factor: number): void;
  focus(tabId: ID): void;

  insertText(tabId: ID, text: string, mode: InsertMode): Promise<InsertResult>;
  captureSnapshot(tabId: ID): Promise<string | null>;
  /** While HTML overlays cover the stage: swap visible native views for snapshots. Returns slot → snapshot URL. */
  setOverlayActive(active: boolean): Promise<Partial<Record<SlotId, string | null>>>;

  openManagedWindow(tabId: ID): Promise<void>;  // same partition, standalone window (pop-out)
  openExternal(url: string): Promise<void>;     // system browser; http(s) only
  preflight(url: string): Promise<PreflightResult>;
  clearProfileData(profileId: ID): Promise<void>;

  on(listener: (e: ViewEvent) => void): () => void;
}
```

The data side has the same kind of boundary: `IDataClient` (repositories over IPC in desktop, Dexie in
the web build), so `entities/*/api` never knows which store is behind it.

### 2.4 Electron specifics that shape the design

**Overlay problem (the #1 UX gotcha).** The command palette, dialogs and menus that cross the stage
would be drawn *under* the native views. Solution: an `OverlayCoordinator` in the renderer counts open
overlays that intersect the stage rect.

* When the count goes 0 → 1: `setOverlayActive(true)` → main runs `capturePage()` on each visible view,
  returns the snapshot URLs, and the renderer paints `<img>`s in the slots. Then main
  `setVisible(false)`s the views.
* When it goes 1 → 0: the views are shown first, then the images are dropped (no flash).
* Sidebar menus that don't touch the stage skip all of this.
* Rejected alternative: a transparent top-layer `WebContentsView` for overlays. Input routing,
  transparency and DPI handling are too fragile. S4 measures the swap latency.

**Bounds sync.** `useViewSlot(ref, slot)` uses a `ResizeObserver` + window `resize`, coalesced by
`requestAnimationFrame`, then `setSlotBounds` (`ipcRenderer.send`, no await). Shell zoom is pinned to
1 so CSS px == DIP; if the user zooms the shell, rects are multiplied by `webFrame.getZoomFactor()`.
Layout animations (drawer/rail open, split resize) use the snapshot swap for their ≤180 ms duration,
then set the final bounds, so the native view never lags behind CSS.

**No white flashes.** `view.setBackgroundColor(themeBg)`. A new or waking view shows a skeleton or the
last snapshot until `did-stop-loading` or the first `page-title-updated`, then crossfades in 120 ms.

**Popups** (`setWindowOpenHandler`):
1. Host in `provider.capabilities.authPopupHosts` (e.g. `accounts.google.com`,
   `login.microsoftonline.com`, `login.live.com`, `appleid.apple.com`), or same-site as the provider →
   `allow` as a sandboxed child window with **the same partition**.
2. Origin of another known provider → new tab in the same profile.
3. Any other `http(s)` → `shell.openExternal` (system browser). Every other scheme is denied.

Top-level navigation inside a view is allowed (it's a browser), and the top bar's domain pill always
shows the real host.

**Permissions** (per partition): deny by default. Always allowed: `clipboard-sanitized-write`,
`fullscreen`. Ask once per (profile, origin), remembered in `site_permissions`: `media` (microphone for
voice modes), `notifications`. Denied: geolocation, MIDI, HID, serial, USB. Display capture asks every
time. Downloads go through `will-download` → a save dialog.

**Input routing.** Once a provider view has focus, the shell renderer gets no `keydown`. So main
registers `before-input-event` on every provider webContents, matches `input.code` + modifiers against
the **reserved set** from `packages/contracts/src/shortcuts.ts`, calls `event.preventDefault()`, and
forwards `{ actionId }` to the shell. Every other key passes through to the page. The shell's own
`keydown` handler uses the same table: one registry, two entry points.

**Clipping without reading the DOM.**
* Right-click → `context-menu` params include `selectionText` (Chromium supplies it from the user's own
  selection) → "Save selection to Clips" / "Save & add note…".
* `Ctrl+Shift+S`: main calls `webContents.copy()` (the same as the user pressing Ctrl+C), waits for
  the clipboard to change (≤500 ms), reads `readText()` + `readHTML()` (HTML → Markdown via turndown,
  which keeps code blocks), then restores the previous clipboard.
* Source URL and title come from the view's navigation state.

**Prompt dispatch.**
1. Make sure the target is awake, waiting for `did-stop-loading` + 400 ms if it was hibernated.
2. `webContents.focus()`.
3. Default `paste` mode: save the clipboard → write the prompt → `webContents.paste()` → restore after
   300 ms. `insertText` mode skips the clipboard.

A toast then says "Pasted into Claude — Work. Review and press Enter." **We never send Enter.** In
two-pane dispatch the targets run one after another. Every dispatch is logged in `prompt_history`. If
the provider has a *verified* `promptUrlTemplate`, there's a separate explicit action, "Open new chat
with this prompt," which navigates to the provider's own URL feature.

### 2.5 Lifecycle and Memory Guard

```
               ensureView()               showInSlot()
   (none) ----------------> BACKGROUND <---------------> ACTIVE (in pane-0 / pane-1)
                              |    ^       clearSlot()
     idle / count / budget    |    |  wake: click, Alt+n, dispatch, palette
                              v    |
                           HIBERNATED   webContents closed; url, title, favicon, snapshot kept
   any state --render-process-gone--> CRASHED card  (Reload = recreate)
```

* **ACTIVE:** attached to a slot and visible.
* **BACKGROUND:** detached (`removeChildView`) and still alive, with `setBackgroundThrottling(true)`.
  Audio keeps playing, so voice replies continue.
* **HIBERNATED:** snapshot taken, `view.webContents.close()` called. A `WebContentsView` does **not**
  destroy its webContents when removed, so this explicit close is what frees the renderer.
* **On app start**, every tab restores as HIBERNATED and only the tabs in panes wake. Startup is
  instant.

**Policy** (runs every 30 s and on every tab switch):

* Candidates are BACKGROUND views. Exempt: `keepAlive` tabs, audible tabs (`isCurrentlyAudible()`),
  tabs still loading, user input in the last 2 min, a pending dispatch, or backgrounded < 60 s ago.
* **Idle rule:** backgrounded ≥ `idleMinutes` (default 15; 1–120 or never) → hibernate.
* **Count rule:** live views > `maxLiveViews` (default 4, including active ones) → hibernate the
  least recently used.
* **Budget rule:** total provider working set > `memoryBudgetMB` (default 2500) → hibernate LRU until
  under budget. If Chromium puts two same-site views in one process, that process's memory is split
  evenly between them. That's good enough for LRU.

**Wake** recreates the view in the same partition and runs `loadURL(lastUrl)`. The dimmed snapshot shows
instantly, so it *feels* instant even though the real load takes 1–3 s (estimate).

**Scroll, honestly:** BACKGROUND keeps everything, including scroll. HIBERNATED keeps the URL, title,
favicon and a snapshot, but **not scroll position**, because we don't read the page. Chat apps reopen
at the latest message, which is the usual case.

The rail footer shows a **memory meter**: live views, MB used and the budget. Clicking it opens
"Hibernate all background tabs."

### 2.6 Preflight and the Fallback Engine

**Preflight** runs on provider create/edit, on "Re-check," and lazily when the result is older than
7 days.

* **Request:** in desktop mode, main-process `fetch` from a **cookie-less** session (it measures the
  public response). Manual redirects (≤ 5 hops), an 8 s timeout, `GET` with `Accept: text/html` (many
  servers mishandle `HEAD`), body aborted after the headers arrive.
* **`X-Frame-Options`:** `DENY` / `SAMEORIGIN` / the obsolete `ALLOW-FROM` → not frameable.
* **CSP:** every `content-security-policy` header is parsed, since each one is enforced (report-only
  headers are ignored). For `frame-ancestors`: `'none'` → no; `'self'` → no; a source list → yes only if
  it matches our origin (web mode); `*` → yes; directive missing → defer to XFO.
* **Challenge detection:** 403/503 with `cf-mitigated: challenge` or a known challenge marker →
  `challenge: true`. That's **inconclusive**, so it doesn't mark the provider broken.
* **Network errors:** `ECONNREFUSED` on loopback → "local service not running" (Open WebUI / Ollama
  front-ends).
* **`resolveEmbedMode(hostCaps, provider, preflight)`:**
  * desktop → `native`, unless the user or a curated flag set `external`;
  * web → `iframe` if frameable and not overridden, otherwise `external`;
  * curated built-in flags win over inconclusive results.

**SSRF note (web build only):** `/api/preflight` binds to `127.0.0.1` and rejects non-http(s) URLs. In
any non-local deployment it also rejects private address ranges, and it must never be exposed publicly
without auth. In desktop mode it's an in-process call and nothing is exposed.

**Fallback Engine:** `deriveStageState(tab, runtime, provider)` → exactly one state per pane, so a pane
is never a white rectangle.

| Stage state | Trigger | What the pane shows |
|---|---|---|
| `loading` | View created, nothing painted yet | Snapshot or a provider-colored skeleton |
| `live` | `did-stop-loading` | The native view |
| `hibernated` | Lifecycle | Dimmed snapshot + "Wake" (selecting the tab wakes it automatically) |
| `external` | `embedMode = external` | **Launcher card:** Open in managed window · Open in system browser · notes for this chat · recent prompts with quick-copy · pinned chats for this provider |
| `auth-blocked` | Navigation matches `authBlockedPatterns`, or the user flagged it | Explanation + "Try another sign-in method" · "Open in system browser" · "Mark resolved" |
| `load-failed` | `did-fail-load` on the main frame, code ≠ −3 (`ERR_ABORTED`) | Human error text. Loopback → "Is Open WebUI running on :3000?" + auto-retry with backoff (2, 4, 8 … 60 s) |
| `crashed` | `render-process-gone` | Reason + "Reload" (recreates the view) |
| `unresponsive` | `unresponsive` event | Non-blocking banner: "Wait / Reload" |

```ts
export type StageState =
  | { kind: 'loading' }
  | { kind: 'live' }
  | { kind: 'hibernated'; snapshotUrl: string | null }
  | { kind: 'external'; reason: 'provider-setting' | 'not-frameable' | 'auth-restricted' }
  | { kind: 'auth-blocked'; url: string }
  | { kind: 'load-failed'; code: number; description: string; isLoopback: boolean; retryInMs: number | null }
  | { kind: 'crashed'; reason: string }
  | { kind: 'unresponsive' };
```

Desktop has two meanings of "managed window." **Managed window** is a standalone Electron window on
the *same partition* (a pop-out, e.g. to a second monitor). **System browser** is `shell.openExternal`,
which uses the user's own browser and cookies. In web mode, "managed window" is a named
`window.open(url, 'acc-<tabId>', 'popup')` that gets reused.

### 2.7 Typed IPC

```ts
// packages/contracts/src/ipc.ts — request/response channels (renderer → main, invoke)
export type IpcInvoke = {
  'view.ensure':       { req: ViewSpec; res: void };
  'view.show':         { req: { tabId: ID; slot: SlotId; bounds: Rect }; res: void };
  'view.lifecycle':    { req: { tabId: ID; state: 'background' | 'hibernated' }; res: void };
  'view.destroy':      { req: { tabId: ID }; res: void };
  'view.navigate':     { req: { tabId: ID; url: string }; res: void };
  'view.insertText':   { req: { tabId: ID; text: string; mode: InsertMode }; res: InsertResult };
  'view.snapshot':     { req: { tabId: ID }; res: string | null };
  'view.overlay':      { req: { active: boolean }; res: Partial<Record<SlotId, string | null>> };
  'view.popout':       { req: { tabId: ID }; res: void };
  'shell.openExternal':{ req: { url: string }; res: void };
  'preflight.run':     { req: { url: string }; res: PreflightResult };
  'profile.clearData': { req: { profileId: ID }; res: void };
  'repo':              { req: RepoRequest; res: unknown };   // narrowed by RepoContract below
  'search.query':      { req: { q: string; kinds?: SearchKind[]; limit?: number }; res: SearchHit[] };
  'data.export':       { req: { format: 'json' | 'markdown'; dir: string }; res: { files: number } };
  'data.backup':       { req: { dir?: string }; res: { path: string } };
};
// fire-and-forget (renderer → main, send)
export type IpcSend = {
  'view.bounds':  { slot: SlotId; bounds: Rect };
  'view.clearSlot': { slot: SlotId };
  'view.history': { tabId: ID; action: 'back' | 'forward' | 'reload' | 'hard-reload' | 'stop' };
  'view.focus':   { tabId: ID };
  'view.zoom':    { tabId: ID; factor: number };
};
// events (main → renderer)
export type IpcEvents = {
  'view.event': ViewEvent;
  'db.changed': { entity: EntityName; ids: ID[] };
};
```

`RepoContract` maps `{ entity, op }` (`list | get | upsert | delete | reorder`) to typed args and
results. Each channel has a zod schema in `contracts`. Main's `handle()` wrapper rejects any sender
whose `senderFrame.origin` isn't `app://shell` (or the dev localhost origin), then parses the request.
The preload exposes one frozen object, `window.acc`, generated from these maps.

### 2.8 Security checklist

* **Shell:** `contextIsolation`, `sandbox`, `nodeIntegration: false`. Strict CSP on `app://`:
  `default-src 'self'; img-src 'self' data: acc-snapshot: https:; connect-src 'self'`, no remote
  scripts. Every navigation away from `app://shell` and every `window.open` is blocked.
* **Provider views:** `sandbox`, `contextIsolation`, **no preload**, `nodeIntegration: false`,
  `webviewTag: false`, `safeDialogs`, spellcheck on.
* **Global guard:** `app.on('web-contents-created')` blocks `<webview>` attachment and installs the
  popup, navigation and permission handlers on every new webContents.
* **Fuses (`@electron/fuses`):** `RunAsNode` off, `EnableNodeOptionsEnvironmentVariable` off,
  `EnableNodeCliInspectArguments` off, `EnableCookieEncryption` on,
  `EnableEmbeddedAsarIntegrityValidation` on, `OnlyLoadAppFromAsar` on.
* **Zero telemetry:** no analytics SDKs, `crashReporter` never started, no remote config. Auto-update
  is off (opt-in in Phase 2). Provider sites still run their own analytics, so the promise covers the
  shell only, and the About page says so.
* **Snapshots** contain on-screen chat content. They're stored locally only, deleted when a closed tab
  is purged, can be turned off in Settings, and can be cleared with "Clear snapshots."
* **Database:** unencrypted in the MVP (protected by the OS user account); SQLCipher + app lock in
  Phase 2.

---

## 3. Data

### 3.1 Ownership boundary

| Data | Owner | Lives in | Do we read or store it? |
|---|---|---|---|
| Chat transcripts, model choice, provider settings, account | **Provider** | Provider servers; provider storage inside the partition | **Never** |
| Cookies / local storage per profile | Provider (on your disk) | `userData/Partitions/acc-<profileId>` | Managed by Chromium, cookies encrypted; we only *clear* them when a profile is deleted; **never exported** |
| Tab URL, title, favicon, zoom | Workspace | `tabs` | Yes (like browser history) |
| Pinned chat deep links, favorites | Workspace | `pinned_chats`, `favorites` | Yes |
| Notes, templates, prompt history, drafts, clips | Workspace | SQLite | Yes, plus FTS index |
| Snapshots | Workspace | `userData/snapshots` | Yes, local only, optional |

### 3.2 Domain types (`packages/contracts/src/domain.ts`)

```ts
export type ID = string;        // ULID: sortable by creation time
export type EpochMs = number;
export type SortKey = string;   // fractional index (fractional-indexing): reorder without renumbering

/* ── Providers & profiles ───────────────────────────────────────────── */
export type EmbedMode = 'native' | 'iframe' | 'external';
export type AuthRestriction = 'google-embedded-signin' | 'user-reported';

export interface ProviderCapabilities {
  embedMode: EmbedMode;                 // preferred; the effective mode comes from resolveEmbedMode()
  authRestricted: AuthRestriction | null;
  authPopupHosts: string[];             // popups allowed as in-session child windows (OAuth/SSO)
  authBlockedPatterns: string[];        // regex sources: "provider refused sign-in in this app"
  chatUrlPattern: string | null;        // regex source with one capture group for the chat id
  promptUrlTemplate: string | null;     // `{q}` placeholder; null until verified (S2)
  dispatchMode: 'paste' | 'insertText' | 'disabled';
  multiSession: boolean;                // may run under several profiles at once
}

export interface PreflightResult {
  url: string;
  finalUrl: string;
  status: number | null;
  reachable: boolean;
  xFrameOptions: string | null;
  cspFrameAncestors: string[] | null;   // null = no frame-ancestors directive
  frameable: boolean;
  challenge: boolean;                   // bot challenge seen → inconclusive
  error: string | null;                 // e.g. 'ECONNREFUSED', 'TIMEOUT', 'TLS'
  checkedAt: EpochMs;
}

export interface Provider {
  id: ID;
  slug: string;                         // 'claude', 'gemini', 'custom-open-webui'
  name: string;
  kind: 'builtin' | 'custom';
  homeUrl: string;                      // where "New session" lands
  origin: string;                       // derived from homeUrl
  color: string;                        // accent, hex
  iconDataUrl: string | null;           // cached runtime favicon or a user upload
  capabilities: ProviderCapabilities;   // curated (built-in) or detected (custom)
  capabilityOverride: Partial<ProviderCapabilities> | null; // user edits win
  lastPreflight: PreflightResult | null;
  enabled: boolean;
  sortKey: SortKey;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface Profile {
  id: ID;
  name: string;                         // 'Personal', 'Work'
  color: string;
  partition: string;                    // 'persist:acc-<id>', assigned by main, immutable
  isDefault: boolean;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

/* ── Workspace ───────────────────────────────────────────────────────── */
export interface Space {                // Arc-style space; shows as an icon in the Discord-style rail
  id: ID;
  name: string;
  icon: string;                         // lucide icon name or emoji
  color: string;
  defaultProfileId: ID | null;          // new sessions in this space use this profile
  sortKey: SortKey;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface Folder {
  id: ID;
  spaceId: ID;
  name: string;
  collapsed: boolean;
  sortKey: SortKey;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

/** A tab is one live/hibernatable instance of a session (= provider × profile). */
export interface Tab {
  id: ID;
  spaceId: ID;
  folderId: ID | null;
  providerId: ID;
  profileId: ID;
  isolated: boolean;                    // own partition 'persist:acc-<profileId>-<providerId>'
  url: string;                          // last committed URL
  title: string;
  faviconUrl: string | null;
  pinned: boolean;                      // Arc "pinned" section: survives "Clear today"
  keepAlive: boolean;                   // exempt from hibernation
  zoomFactor: number;
  snapshotPath: string | null;
  sortKey: SortKey;
  lastActiveAt: EpochMs;
  lastVisibleAt: EpochMs;
  closedAt: EpochMs | null;             // soft close → Ctrl+Shift+T; purged after 7 days
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface PinnedChat {           // deep link to one specific conversation
  id: ID;
  providerId: ID;
  profileId: ID;
  spaceId: ID | null;                   // null = visible in every space
  url: string;
  chatKey: string;                      // normalized (origin + path), used for matching and notes
  title: string;
  favorite: boolean;
  sortKey: SortKey;
  createdAt: EpochMs;
  lastOpenedAt: EpochMs | null;
}

export interface Favorite {             // Arc-style favorites grid
  id: ID;
  kind: 'session' | 'pinned-chat' | 'prompt' | 'note';
  refId: ID;                            // providerId for 'session'
  profileId: ID | null;                 // for 'session'
  spaceId: ID | null;                   // null = global
  sortKey: SortKey;
  createdAt: EpochMs;
}

/* ── Notes, prompts, clips ──────────────────────────────────────────── */
export type NoteScope = 'global' | 'space' | 'provider' | 'chat';

export interface Note {
  id: ID;
  title: string;
  bodyMd: string;
  scope: NoteScope;
  spaceId: ID | null;                   // scope 'space'
  providerId: ID | null;                // scope 'provider' | 'chat'
  chatKey: string | null;               // scope 'chat': reappears whenever that chat is open
  tags: string[];
  archived: boolean;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface PromptVariable {       // body syntax: {{name}} or {{name|default}}
  name: string;
  label: string | null;
  defaultValue: string;
  multiline: boolean;
}

export interface PromptTemplate {
  id: ID;
  title: string;
  body: string;
  variables: PromptVariable[];          // parsed from the body, editable metadata
  tags: string[];
  favorite: boolean;
  usageCount: number;
  lastUsedAt: EpochMs | null;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export type PromptAction = 'staged' | 'copied' | 'dispatched' | 'deep-linked';

export interface DispatchTargetRecord {
  tabId: ID;
  providerId: ID;
  profileId: ID;
  url: string;
  result: 'pasted' | 'inserted' | 'failed' | 'skipped';
}

export interface PromptHistoryEntry {   // written automatically on stage/copy/dispatch
  id: ID;
  body: string;                         // rendered text (variables filled in)
  templateId: ID | null;
  variables: Record<string, string> | null;
  action: PromptAction;
  targets: DispatchTargetRecord[];      // empty for 'staged' / 'copied'
  createdAt: EpochMs;
}

export interface Draft {                // composer autosave; one per space, plus 'global'
  id: ID;                               // spaceId or 'global'
  body: string;
  templateId: ID | null;
  variables: Record<string, string>;
  updatedAt: EpochMs;
}

export type CaptureMethod = 'context-menu' | 'shortcut' | 'clipboard' | 'manual' | 'extension';

export interface Clip {
  id: ID;
  bodyText: string;
  bodyMd: string | null;                // from clipboard HTML via turndown
  sourceProviderId: ID | null;
  sourceProfileId: ID | null;
  sourceUrl: string | null;
  sourceTitle: string | null;
  chatKey: string | null;
  captureMethod: CaptureMethod;
  tags: string[];
  note: string | null;
  favorite: boolean;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface SitePermission {
  id: ID;
  profileId: ID;
  origin: string;
  permission: 'media' | 'notifications' | 'clipboard-read';
  decision: 'allow' | 'deny';
  updatedAt: EpochMs;
}

export interface AppSettings {
  hibernation: { idleMinutes: number | null; maxLiveViews: number; memoryBudgetMB: number; snapshots: boolean };
  dispatch: { restoreClipboard: boolean; confirmMultiPane: boolean };
  history: { retentionDays: number; maxEntries: number };
  userAgent: 'chromium' | 'electron-default';
  shortcuts: Record<string, string | null>;   // actionId → accelerator override (null = unbound)
  passthroughShortcuts: Record<ID, string[]>; // providerId → actionIds left to the site
  theme: 'dark' | 'light' | 'system';
  reduceMotion: 'system' | 'on' | 'off';
  backup: { dir: string | null; keepDaily: number };
}
```

A compile-time type test checks that Drizzle's `InferSelectModel<…>` for each table matches these
interfaces. `contracts` stays free of Drizzle so the shell can import it.

### 3.3 Storage schema (Drizzle, SQLite)

```ts
// apps/desktop/src/main/db/schema.ts
import { sqliteTable, text, integer, real, index, uniqueIndex } from 'drizzle-orm/sqlite-core';
import type * as C from '@acc/contracts';

const pk = () => text('id').primaryKey();
const ms = (n: string) => integer(n, { mode: 'number' });
const bool = (n: string) => integer(n, { mode: 'boolean' });
const json = <T>(n: string) => text(n, { mode: 'json' }).$type<T>();
const stamps = { createdAt: ms('created_at').notNull(), updatedAt: ms('updated_at').notNull() };

export const profiles = sqliteTable('profiles', {
  id: pk(), name: text('name').notNull(), color: text('color').notNull(),
  partition: text('partition').notNull().unique(),
  isDefault: bool('is_default').notNull().default(false), ...stamps,
});

export const providers = sqliteTable('providers', {
  id: pk(), slug: text('slug').notNull().unique(), name: text('name').notNull(),
  kind: text('kind', { enum: ['builtin', 'custom'] }).notNull(),
  homeUrl: text('home_url').notNull(), origin: text('origin').notNull(),
  color: text('color').notNull(), iconDataUrl: text('icon_data_url'),
  capabilities: json<C.ProviderCapabilities>('capabilities').notNull(),
  capabilityOverride: json<Partial<C.ProviderCapabilities>>('capability_override'),
  lastPreflight: json<C.PreflightResult>('last_preflight'),
  enabled: bool('enabled').notNull().default(true),
  sortKey: text('sort_key').notNull(), ...stamps,
});

export const spaces = sqliteTable('spaces', {
  id: pk(), name: text('name').notNull(), icon: text('icon').notNull(), color: text('color').notNull(),
  defaultProfileId: text('default_profile_id').references(() => profiles.id, { onDelete: 'set null' }),
  sortKey: text('sort_key').notNull(), ...stamps,
});

export const folders = sqliteTable('folders', {
  id: pk(), spaceId: text('space_id').notNull().references(() => spaces.id, { onDelete: 'cascade' }),
  name: text('name').notNull(), collapsed: bool('collapsed').notNull().default(false),
  sortKey: text('sort_key').notNull(), ...stamps,
}, (t) => [index('folders_space_idx').on(t.spaceId, t.sortKey)]);

export const tabs = sqliteTable('tabs', {
  id: pk(),
  spaceId: text('space_id').notNull().references(() => spaces.id, { onDelete: 'cascade' }),
  folderId: text('folder_id').references(() => folders.id, { onDelete: 'set null' }),
  providerId: text('provider_id').notNull().references(() => providers.id, { onDelete: 'restrict' }),
  profileId: text('profile_id').notNull().references(() => profiles.id, { onDelete: 'cascade' }),
  isolated: bool('isolated').notNull().default(false),
  url: text('url').notNull(), title: text('title').notNull().default(''), faviconUrl: text('favicon_url'),
  pinned: bool('pinned').notNull().default(false), keepAlive: bool('keep_alive').notNull().default(false),
  zoomFactor: real('zoom_factor').notNull().default(1), snapshotPath: text('snapshot_path'),
  sortKey: text('sort_key').notNull(),
  lastActiveAt: ms('last_active_at').notNull(), lastVisibleAt: ms('last_visible_at').notNull(),
  closedAt: ms('closed_at'), ...stamps,
}, (t) => [
  index('tabs_space_idx').on(t.spaceId, t.closedAt, t.sortKey),
  index('tabs_session_idx').on(t.providerId, t.profileId),
]);

export const pinnedChats = sqliteTable('pinned_chats', {
  id: pk(),
  providerId: text('provider_id').notNull().references(() => providers.id, { onDelete: 'cascade' }),
  profileId: text('profile_id').notNull().references(() => profiles.id, { onDelete: 'cascade' }),
  spaceId: text('space_id').references(() => spaces.id, { onDelete: 'set null' }),
  url: text('url').notNull(), chatKey: text('chat_key').notNull(), title: text('title').notNull(),
  favorite: bool('favorite').notNull().default(false), sortKey: text('sort_key').notNull(),
  createdAt: ms('created_at').notNull(), lastOpenedAt: ms('last_opened_at'),
}, (t) => [uniqueIndex('pinned_chats_unique').on(t.profileId, t.chatKey)]);

export const favorites = sqliteTable('favorites', {
  id: pk(), kind: text('kind', { enum: ['session', 'pinned-chat', 'prompt', 'note'] }).notNull(),
  refId: text('ref_id').notNull(), profileId: text('profile_id'), spaceId: text('space_id'),
  sortKey: text('sort_key').notNull(), createdAt: ms('created_at').notNull(),
}, (t) => [uniqueIndex('favorites_unique').on(t.spaceId, t.kind, t.refId, t.profileId)]);

export const notes = sqliteTable('notes', {
  id: pk(), title: text('title').notNull().default(''), bodyMd: text('body_md').notNull().default(''),
  scope: text('scope', { enum: ['global', 'space', 'provider', 'chat'] }).notNull(),
  spaceId: text('space_id').references(() => spaces.id, { onDelete: 'set null' }),
  providerId: text('provider_id').references(() => providers.id, { onDelete: 'set null' }),
  chatKey: text('chat_key'),
  tags: json<string[]>('tags').notNull().$defaultFn(() => []),
  archived: bool('archived').notNull().default(false), ...stamps,
}, (t) => [index('notes_chat_idx').on(t.chatKey), index('notes_scope_idx').on(t.scope, t.spaceId)]);

export const promptTemplates = sqliteTable('prompt_templates', {
  id: pk(), title: text('title').notNull(), body: text('body').notNull(),
  variables: json<C.PromptVariable[]>('variables').notNull().$defaultFn(() => []),
  tags: json<string[]>('tags').notNull().$defaultFn(() => []),
  favorite: bool('favorite').notNull().default(false),
  usageCount: integer('usage_count').notNull().default(0), lastUsedAt: ms('last_used_at'), ...stamps,
});

export const promptHistory = sqliteTable('prompt_history', {
  id: pk(), body: text('body').notNull(),
  templateId: text('template_id').references(() => promptTemplates.id, { onDelete: 'set null' }),
  variables: json<Record<string, string>>('variables'),
  action: text('action', { enum: ['staged', 'copied', 'dispatched', 'deep-linked'] }).notNull(),
  targets: json<C.DispatchTargetRecord[]>('targets').notNull().$defaultFn(() => []),
  createdAt: ms('created_at').notNull(),
}, (t) => [index('prompt_history_created_idx').on(t.createdAt)]);

export const drafts = sqliteTable('drafts', {
  id: pk(), body: text('body').notNull().default(''), templateId: text('template_id'),
  variables: json<Record<string, string>>('variables').notNull().$defaultFn(() => ({})),
  updatedAt: ms('updated_at').notNull(),
});

export const clips = sqliteTable('clips', {
  id: pk(), bodyText: text('body_text').notNull(), bodyMd: text('body_md'),
  sourceProviderId: text('source_provider_id').references(() => providers.id, { onDelete: 'set null' }),
  sourceProfileId: text('source_profile_id').references(() => profiles.id, { onDelete: 'set null' }),
  sourceUrl: text('source_url'), sourceTitle: text('source_title'), chatKey: text('chat_key'),
  captureMethod: text('capture_method', { enum: ['context-menu', 'shortcut', 'clipboard', 'manual', 'extension'] }).notNull(),
  tags: json<string[]>('tags').notNull().$defaultFn(() => []),
  note: text('note'), favorite: bool('favorite').notNull().default(false), ...stamps,
}, (t) => [index('clips_created_idx').on(t.createdAt), index('clips_chat_idx').on(t.chatKey)]);

export const sitePermissions = sqliteTable('site_permissions', {
  id: pk(), profileId: text('profile_id').notNull().references(() => profiles.id, { onDelete: 'cascade' }),
  origin: text('origin').notNull(),
  permission: text('permission', { enum: ['media', 'notifications', 'clipboard-read'] }).notNull(),
  decision: text('decision', { enum: ['allow', 'deny'] }).notNull(), updatedAt: ms('updated_at').notNull(),
}, (t) => [uniqueIndex('site_permissions_unique').on(t.profileId, t.origin, t.permission)]);

export const settings = sqliteTable('settings', {
  key: text('key').primaryKey(), value: json<unknown>('value').notNull(), updatedAt: ms('updated_at').notNull(),
});
```

**Full-text search** is a hand-written migration, because Drizzle doesn't model FTS5:

```sql
PRAGMA journal_mode = WAL;  -- set at connection open, together with foreign_keys = ON

CREATE VIRTUAL TABLE search_fts USING fts5(
  title, body, tags, kind UNINDEXED, ref_id UNINDEXED,
  tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3'
);

-- Pattern per source (shown for notes). Same for prompt_templates ('prompt'), prompt_history ('history'),
-- clips ('clip'), pinned_chats ('chat': title + url) and tabs ('tab': title + url, only WHERE closed_at IS NULL).
CREATE TRIGGER notes_fts_ai AFTER INSERT ON notes BEGIN
  INSERT INTO search_fts(title, body, tags, kind, ref_id) VALUES (new.title, new.body_md, new.tags, 'note', new.id);
END;
CREATE TRIGGER notes_fts_au AFTER UPDATE ON notes BEGIN
  DELETE FROM search_fts WHERE kind = 'note' AND ref_id = old.id;
  INSERT INTO search_fts(title, body, tags, kind, ref_id) VALUES (new.title, new.body_md, new.tags, 'note', new.id);
END;
CREATE TRIGGER notes_fts_ad AFTER DELETE ON notes BEGIN
  DELETE FROM search_fts WHERE kind = 'note' AND ref_id = old.id;
END;

-- Query (user input is tokenized and turned into prefix terms: "foo"* "bar"*)
SELECT kind, ref_id,
       snippet(search_fts, 1, '[', ']', '…', 12) AS snippet,
       bm25(search_fts, 5.0, 1.0, 2.0)          AS rank
FROM search_fts WHERE search_fts MATCH ? ORDER BY rank LIMIT 50;
```

Deleting by an `UNINDEXED` column scans the table, which is fine at personal scale (tens of thousands
of rows). If it ever matters, Phase 2 switches to external-content FTS keyed by `rowid`.

**Seed (built-ins):** Gemini (`gemini.google.com/app`, `authRestricted: 'google-embedded-signin'`
pending S1), Microsoft Copilot (`copilot.microsoft.com`), Claude (`claude.ai/new`), Venice AI
(`venice.ai/chat`), HuggingChat (`huggingface.co/chat`), Perplexity (`www.perplexity.ai`), Chai (URL
and mode pending S1 → `external`), Character.AI (`character.ai`). Also seeded: profiles *Personal*
(default) and *Work*, plus one space *Home*. All `promptUrlTemplate`s start as `null`.

**Retention:** prompt history keeps 180 days / 5,000 entries (configurable). An identical body logged
within 60 s merges into the previous entry instead of adding a row.

### 3.4 Why SQLite, not Dexie (for desktop)

* **Single writer.** Main owns the data, so the shell, pop-out windows and the Phase 2 extension bridge
  all use one API. IndexedDB would be tied to one renderer origin.
* **Global search.** FTS5 gives ranking (`bm25`) and snippets out of the box. Dexie would need a
  hand-rolled index or an in-memory engine.
* **Integrity.** Foreign keys, transactions and versioned migrations via drizzle-kit.
* **Backup.** One file. `db.backup()` takes an online copy you can open in any SQLite tool.
* **Costs, stated:**
  * better-sqlite3 is a native module, rebuilt for Electron's ABI (`electron-builder install-app-deps`).
  * It's synchronous. Personal-scale queries take well under a millisecond, but exports and FTS
    rebuilds go to a `utilityProcess` so they never block view management.
* **Web build (Phase 2):** Dexie behind the same `IDataClient`, so the UI doesn't change.

### 3.5 Zustand store slices

One store, `create<AppState>()(subscribeWithSelector(persist(immer(...), persistConfig)))`, composed
from slices. **SQLite is the source of truth for domain data.** Slices hold UI state plus cached rows,
update optimistically, and refresh on `db.changed`.

```ts
export type PaneContent =
  | { kind: 'tab'; tabId: ID }
  | { kind: 'page'; page: 'new-session' | 'prompts' | 'notes' | 'settings' }
  | { kind: 'empty' };
export type DrawerTab = 'composer' | 'notes' | 'clips';

export interface LayoutSlice {                       // persisted
  sidebarOpen: boolean; sidebarWidth: number;
  drawer: { open: boolean; tab: DrawerTab; width: number };
  split: { enabled: boolean; ratio: number };        // ratio snaps at .33/.5/.67
  panes: [PaneContent, PaneContent];
  focusedPane: 0 | 1;
  overlayDepth: number;                              // not persisted; >0 ⇒ snapshot swap active
  toggleSidebar(): void; toggleDrawer(tab?: DrawerTab): void; toggleSplit(): void;
  setSplitRatio(r: number): void; focusPane(i: 0 | 1): void;
  showInPane(content: PaneContent, pane?: 0 | 1): void;
  pushOverlay(): () => void;                         // returns pop
}

export interface WorkspaceSlice {                    // cache of DB rows (+ activeSpaceId persisted)
  spaces: Record<ID, Space>; spaceOrder: ID[]; activeSpaceId: ID;
  folders: Record<ID, Folder>;
  tabs: Record<ID, Tab>; tabOrder: Record<ID /* spaceId */, ID[]>;
  pinnedChats: Record<ID, PinnedChat>; favorites: Favorite[];
  closedStack: ID[];                                 // Ctrl+Shift+T, max 20
  openSession(i: { providerId: ID; profileId: ID; url?: string; pane?: 0 | 1; reuse?: boolean }): Promise<ID>;
  activateTab(tabId: ID, pane?: 0 | 1): Promise<void>;
  activateByIndex(n: number): void;                  // Alt+1..9
  closeTab(tabId: ID): Promise<void>; reopenClosed(): Promise<void>;
  moveTab(tabId: ID, to: { spaceId: ID; folderId: ID | null; before?: ID }): Promise<void>;
  setKeepAlive(tabId: ID, v: boolean): Promise<void>;
  pinCurrentChat(tabId: ID): Promise<PinnedChat | null>; // null if the URL isn't a chat URL
  switchSpace(id: ID): void;
}

export interface ViewRuntimeSlice {                  // never persisted; fed by ViewEvents
  runtime: Record<ID, TabRuntime>;
  memory: { liveViews: number; usedMB: number };
  applyViewEvent(e: ViewEvent): void;
}
export interface TabRuntime {
  lifecycle: ViewLifecycle | 'none'; stage: StageState; loading: boolean;
  canGoBack: boolean; canGoForward: boolean; snapshotUrl: string | null;
  memoryMB: number | null; lastInputAt: EpochMs | null;
}

export interface CatalogSlice {
  providers: Record<ID, Provider>; profiles: Record<ID, Profile>;
  upsertProvider(p: ProviderInput): Promise<Provider>;  // runs preflight for custom URLs
  deleteProvider(id: ID): Promise<void>;                // refused while tabs exist (UI offers close-all)
  recheckProvider(id: ID): Promise<PreflightResult>;
  createProfile(i: { name: string; color: string }): Promise<Profile>;
  deleteProfile(id: ID): Promise<void>;                 // clears partition data after confirmation
}

export interface ComposerSlice {
  draft: Draft; target: 'focused' | 'both' | { tabIds: ID[] };
  setBody(s: string): void;                              // autosaves the draft (debounced 500 ms)
  applyTemplate(id: ID): void; setVar(name: string, v: string): void;
  rendered(): { text: string; missing: string[] };
  stage(): Promise<void>; copy(): Promise<void>;         // log 'staged' / 'copied'
  dispatch(): Promise<DispatchTargetRecord[]>;           // log 'dispatched'
}

export interface LibrarySlice {                          // notes, templates, history, clips: cached queries
  notesForContext(ctx: { chatKey?: string; spaceId?: ID; providerId?: ID }): Note[];
  saveNote(n: NoteInput): Promise<Note>;                 // debounced editor saves
  templates: Record<ID, PromptTemplate>; history: PromptHistoryEntry[];
  clips: Record<ID, Clip>; saveClip(c: ClipInput): Promise<Clip>;
}

export interface PaletteSlice { open: boolean; mode: 'commands' | 'search'; query: string; setOpen(o: boolean, mode?: PaletteSlice['mode']): void }
export interface SettingsSlice { settings: AppSettings; updateSettings(p: DeepPartial<AppSettings>): Promise<void> }

export type AppState = LayoutSlice & WorkspaceSlice & ViewRuntimeSlice & CatalogSlice
  & ComposerSlice & LibrarySlice & PaletteSlice & SettingsSlice;
```

**Persistence config:** `name: 'acc.ui'`, `version: 1` (+ `migrate`). `partialize` keeps only layout
and `activeSpaceId`. Storage is a `StateStorage` backed by the `settings` table over IPC (desktop) or
by `localStorage` (web). `skipHydration: true`, and `bootstrap.ts` rehydrates before the first paint,
so the UI doesn't flash its default layout.

### 3.6 Export and backup

* **JSON:** `{ "format": "ai-command-center-export", "version": 1, "exportedAt": …, "data": { profiles, providers, spaces, folders, tabs, pinnedChats, favorites, notes, promptTemplates, promptHistory, drafts, clips, settings } }`.
  **Never** includes cookies or partitions (those are provider credentials). Snapshots are optional.
  Import merges by `id`, and the newer `updatedAt` wins.
* **Markdown:**
  * `notes/<space>/<slug>.md` with YAML front matter (id, scope, provider, chat URL, tags, dates);
  * `clips/<yyyy-mm>/<slug>.md`;
  * `prompts/<slug>.md` with the variables in front matter.
* **Backup:** `db.backup()` → `acc-YYYYMMDD-HHmm.sqlite` in a folder you choose; 7 daily copies are
  kept. Pointing it at a cloud-synced folder gives you an offsite backup without us running a service.
  Restoring from `.sqlite` replaces the DB after a confirmation, then the app restarts.

---

## 4. Folder structure and component hierarchy

### 4.1 Monorepo (pnpm workspaces, TypeScript strict everywhere)

`tsconfig.base.json` sets `strict`, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes` and
`verbatimModuleSyntax`.

```
ai-command-center/
├─ package.json · pnpm-workspace.yaml · tsconfig.base.json · eslint.config.js
├─ docs/stage-1-architecture.md                 ← this file
├─ packages/
│  ├─ contracts/        domain.ts · view-host.ts · ipc.ts (+ zod) · shortcuts.ts · stage.ts · export-format.ts
│  └─ provider-catalog/ builtins.ts (seed + curated capability flags) · resolve-embed-mode.ts · chat-key.ts
├─ apps/
│  ├─ desktop/                                  Electron main + preload (esbuild via tsup), electron-builder
│  │  └─ src/
│  │     ├─ main/
│  │     │  ├─ index.ts                         bootstrap, single-instance lock, fuses check
│  │     │  ├─ protocol.ts                      app:// (static Next export) · acc-snapshot://
│  │     │  ├─ window/main-window.ts
│  │     │  ├─ views/  view-manager.ts · memory-guard.ts · snapshot-store.ts · popup-policy.ts
│  │     │  │          permission-policy.ts · input-router.ts · context-menu.ts · text-dispatch.ts · user-agent.ts
│  │     │  ├─ sessions/partitions.ts
│  │     │  ├─ preflight/ preflight.ts · csp.ts · classify.ts
│  │     │  ├─ db/  client.ts · schema.ts · migrations/ (drizzle-kit + 0001_fts.sql) · seed.ts · backup.ts · export.ts
│  │     │  │      repositories/ providers · profiles · spaces · folders · tabs · pinned-chats · favorites
│  │     │  │                    notes · templates · history · drafts · clips · permissions · settings · search
│  │     │  ├─ ipc/  router.ts · guard.ts · handlers/*.ts
│  │     │  └─ security/ web-contents-guard.ts · shell-csp.ts
│  │     └─ preload/shell.ts                    contextBridge → window.acc (typed, frozen)
│  └─ shell/                                    Next.js App Router UI (static export for desktop)
│     ├─ app/                                   routing only: layout.tsx · page.tsx · globals.css
│     └─ src/                                   Feature-Sliced Design
│        ├─ core/                               FSD "app" layer (renamed so it doesn't clash with Next's app/)
│        │  ├─ providers/  HostProvider · DataProvider · ThemeProvider · MotionProvider · TooltipProvider
│        │  ├─ store/      create-store.ts · persist-storage.ts · slices index
│        │  └─ bootstrap.ts                     hydrate from DB, subscribe to view/db events, register shortcuts
│        ├─ widgets/   app-shell · top-bar · space-rail · sidebar · center-stage · right-drawer
│        │             command-palette · fallback-card · internal-pages (new-session, prompts, notes, settings)
│        ├─ features/  open-session · switch-tab · toggle-split · toggle-drawer · pin-chat · favorite-item
│        │             hibernate-tab · compose-prompt · dispatch-prompt · clip-selection · manage-providers
│        │             manage-profiles · global-search · export-backup · edit-shortcuts · open-url-in-session
│        ├─ entities/  provider · profile · space · folder · tab · pinned-chat · note · prompt · clip
│        │             (each: model/ slice + selectors · api/ IDataClient calls · ui/ dumb components)
│        └─ shared/
│           ├─ ui/       shadcn components (Command, Dialog, Popover, Tabs, Tooltip, ResizablePanel …)
│           ├─ host/     host-context.tsx · electron-view-host.ts · iframe-view-host.ts · use-view-slot.ts
│           ├─ data/     data-client.ts (IDataClient) · ipc-data-client.ts
│           ├─ keyboard/ registry.ts · use-shortcut.ts · format-accelerator.ts
│           ├─ lib/      ulid · fractional-index · template-render · url-normalize · cn
│           └─ config/   layout-tokens.ts · motion-tokens.ts
└─ tests/  unit (Vitest) · e2e (Playwright `_electron`, hidden windows) · fixtures (local fake "provider" server)
```

**Import rule:** `core → widgets → features → entities → shared`, downward only, enforced with
`eslint-plugin-boundaries`. `contracts` is the only package shared between main and shell.

**Libraries:**
* Next.js (App Router), Tailwind v4, shadcn/ui (cmdk-based `Command` for the palette), Zustand v5 +
  immer.
* Motion (formerly Framer Motion; `motion/react`), CodeMirror 6 (Markdown), `react-markdown` +
  `rehype-sanitize`.
* zod, ulid, fractional-indexing, turndown (main).
* Electron, better-sqlite3, Drizzle, electron-builder, `@electron/fuses`.

### 4.2 Component hierarchy

```
RootLayout (app/layout.tsx)
└─ AppProviders (core)  Host · Data · Store · Theme · Motion(reducedMotion="user") · Tooltip · Toaster
   └─ AppShell  CSS grid: [top] / [rail | sidebar | stage | drawer]
      ├─ TopBar
      │  ├─ SidebarToggle · ProviderQuickSwitcher (Popover + Command: provider × profile, recents first)
      │  ├─ DomainPill (host · lock · "Open URL in this session") · NavButtons (back/fwd/reload)
      │  └─ SplitToggle · ProfileBadge (active pane's profile) · PaletteTrigger (Ctrl K) · DrawerToggle
      ├─ SpaceRail (always visible, Discord-style)
      │  ├─ RailNavItem × 4  New session · Search · Prompt Library · Notes
      │  ├─ SpaceIcon × n (profile color ring, unread-free) · AddSpaceButton
      │  └─ MemoryMeter · SettingsButton
      ├─ Sidebar (collapsible, Arc-style)
      │  ├─ SpaceHeader (name · default profile)
      │  ├─ FavoritesGrid (4 per row)
      │  ├─ PinnedChatsList
      │  ├─ FolderTree → FolderRow → TabRow (favicon · title · profile dot · zz if hibernated · Alt+n hint)
      │  ├─ TodayTabs → TabRow …
      │  └─ NewSessionButton
      ├─ CenterStage (single | split)
      │  ├─ Pane[0]  PaneHeader (tab title · profile · keep-alive pin · pop-out · close)
      │  │           PaneBody → ViewSlot (native) | DomViewHost (web) | FallbackCard | HibernatedCard | InternalPage
      │  ├─ SplitDivider (6 px hit area, double-click = 50/50)
      │  └─ Pane[1]  …
      ├─ RightDrawer (resizable)
      │  ├─ DrawerTabs  Composer · Notes · Clips
      │  ├─ PromptComposer  TemplatePicker · VariableForm · ComposerEditor · TargetPicker
      │  │                  Actions (Stage · Copy · Paste into N · Save as template) · HistoryList
      │  ├─ ContextNotes    ScopeSwitcher (this chat · this space · global) · MarkdownEditor · NoteList
      │  └─ ClipsPanel      ClipSearch · TagFilter · ClipCard (source chip → opens the chat) …
      └─ OverlayLayer (portals, each registered with OverlayCoordinator)
         CommandPalette · GlobalSearchDialog · ProviderEditorDialog · ProfileManagerDialog
         PermissionPrompt · ConfirmDialog · ShortcutsDialog
```

---

## 5. Layout spec and keyboard map

### 5.1 Dimensions, breakpoints, motion

* **Top bar** 44 px. **Space rail** 56 px (always visible). **Sidebar** 248 px (resize 200–360,
  collapses to 0). **Drawer** 360 px (resize 300–560). **Split divider** 6 px hit area / 1 px line.
  **Minimum pane width** 380 px.
* **Density:** 28 px rows, 8 px radius, 1 px hairline borders. Dark-first, with the provider color used
  only as a 2 px accent (tab dot, pane header underline). Visible focus rings.
* **Breakpoints (window width):**
  * ≥ 1440: everything docked.
  * 1100–1439: opening the drawer while split auto-collapses the sidebar.
  * < 1100: the drawer becomes an overlay sheet (snapshot swap).
  * < 900: split falls back to a single pane (and remembers the second pane).
* **Motion:** 120–180 ms, ease-out, interruptible; `prefers-reduced-motion` → none. Layout-affecting
  motion always uses the snapshot swap (§2.4).

Legend for the diagrams:
* Rail: `NS` new session, `Sr` search, `Pr` prompt library, `Nt` notes, `Co`/`Re`/`Pe` spaces,
  `+` add space, `Mm` memory meter, `St` settings.
* Sidebar: `z` marks a hibernated tab; the digit is its `Alt+n` index.

### 5.2 State A: default (single pane, sidebar open, drawer closed)

```
+----------------------------------------------------------------------------+
| [=] [Claude - Work v]  claude.ai/chat/...  < > R   [Split] (o)Work [^K] [>]|
+----+----------------------+------------------------------------------------+
| NS | v Coding     (o)Work |                                                |
| Sr | * Favorites          |                                                |
| Pr |  [Cl] [Ge] [Pe] [Ve] |                                                |
| Nt | # Pinned chats       |                                                |
|----|  - Refactor plan     |              ACTIVE PROVIDER VIEW              |
| Co |  - Regex helper      |        native WebContentsView in slot 0        |
| Re | > Research  (folder) |                                                |
| Pe | -- Today ----------- |                                                |
| +  |  > Claude - Work   1 |                                                |
|    |    Gemini - Work   2z|                                                |
|    |    Perplexity      3z|                                                |
|----| + New session        |                                                |
| Mm |                      |                                                |
| St |                      |                                                |
+----+----------------------+------------------------------------------------+
  56px        248px                          flex
```

### 5.3 State B: split view + drawer (Composer), sidebar collapsed

```
+----------------------------------------------------------------------------+
| [=] [Claude - Work v]   [Split: 2 panes]  focus: left   (o)Work [^K] [>]   |
+----+-----------------------+-----------------------+-----------------------+
| NS | Claude - Work      [x]| Gemini - Personal  [x]| [Compose]|Notes|Clips |
| Sr |-----------------------|-----------------------| Template: Code review |
| Pr |                       |                       | lang = [TypeScript]   |
| Nt |      CLAUDE VIEW      |      GEMINI VIEW      | .-------------------. |
|----|   (slot 0, focused)   |       (slot 1)        | |Review this code:  | |
| Co |                       |                       | |{{diff}}           | |
| Re |                       |                       | '-------------------' |
| Pe |                       |                       | To: (x) both panes    |
| +  |                       |                       | [Copy] [Paste into 2] |
|----|                       |                       | History: 3 today      |
| Mm |                       |                       |                       |
| St |                       |                       |                       |
+----+-----------------------+-----------------------+-----------------------+
```

The focused pane gets a 2 px accent on its header. `F6` cycles focus between left pane, right pane,
drawer and sidebar. Dragging a tab onto a pane opens it there, and the same tab can't be in both panes.

### 5.4 State C: fallback card (sign-in refused), sidebar collapsed

```
+----------------------------------------------------------------------------+
| [=] [Gemini - Work v]  gemini.google.com        [Split] (o)Work [^K] [>]   |
+----+-----------------------------------------------------------------------+
| NS |                                                                       |
| Sr |         +---------------------------------------------------+         |
| Pr |         |  [Ge] Gemini - Work               sign-in blocked |         |
| Nt |         |  -----------------------------------------------  |         |
|----|         |  Google refused sign-in inside an embedded app.   |         |
| Co |         |  We don't work around it. Choose:                 |         |
| Re |         |                                                   |         |
| Pe |         |  [Open in system browser]  [Try email sign-in]    |         |
| +  |         |  [Open managed window]     [Mark as resolved]     |         |
|    |         |                                                   |         |
|    |         |  Notes for this chat (2)  |  Recent prompts (5)   |         |
|----|         |  - grounding test ideas   |  [copy] Summarize...  |         |
| Mm |         +---------------------------------------------------+         |
| St |                                                                       |
+----+-----------------------------------------------------------------------+
```

All fallback states (§2.6) use this card frame. Only the headline, explanation and primary actions
change.

### 5.5 Other states

* **Hibernated tab selected:** the pane shows the dimmed snapshot with a centered "Waking…" pill. It
  wakes automatically on selection and crossfades to the live view.
* **Command palette:** a centered 640 px dialog, 20% from the top, over a snapshot of the stage.
  Groups: Sessions · Tabs · Pinned chats · Actions · Prompts · Notes · Clips. `>` filters to actions.
  `Esc` returns focus to the last focused pane or field.
* **Internal pages** (Prompt Library, Notes, Settings, New Session) open *in a pane*. For example,
  Notes can sit on the left with Claude on the right.
* **New Session page:** a provider grid × profile picker, an "Open any URL in a profile" field and an
  "Add custom provider" button (runs preflight and shows its result inline).

### 5.6 Keyboard map

Rules:
* Shortcuts match **physical keys** (`code` + modifiers), so they work across keyboard layouts.
* Labels come from the active layout.
* Every shortcut can be rebound in Settings, with conflict detection.
* Only the **reserved** set below is intercepted while a provider page has focus; every other key goes
  to the page. Several AI sites bind `Ctrl/Cmd+K` themselves, so you can hand any reserved shortcut
  back to a specific provider ("passthrough"), and the palette is always reachable on
  `Ctrl/Cmd+Shift+K`.

| Action | Windows / Linux | macOS | Reserved in provider pages |
|---|---|---|---|
| Command palette | `Ctrl+K` | `Cmd+K` | ✅ (passthrough-able) |
| Command palette (always) | `Ctrl+Shift+K` | `Cmd+Shift+K` | ✅ |
| Go to tab 1–8 in space | `Alt+1…8` | `Cmd+1…8` | ✅ |
| Go to last tab | `Alt+9` | `Cmd+9` | ✅ |
| Toggle split view | `Ctrl+\` | `Cmd+\` | ✅ |
| Toggle right drawer | `Ctrl+.` | `Cmd+.` | ✅ |
| Drawer: Composer / Notes / Clips | `Ctrl+Shift+1/2/3` | `Cmd+Shift+1/2/3` | ✅ |
| Toggle sidebar | `Ctrl+Shift+B` | `Cmd+Shift+B` | ✅ |
| Cycle focus (panes → drawer → sidebar) | `F6` / `Shift+F6` | `F6` / `Shift+F6` | ✅ |
| New session | `Ctrl+T` | `Cmd+T` | ✅ |
| Close tab (reopenable) | `Ctrl+W` | `Cmd+W` | ✅ |
| Reopen closed tab | `Ctrl+Shift+T` | `Cmd+Shift+T` | ✅ |
| Open URL in this session (magic links) | `Ctrl+L` | `Cmd+L` | ✅ |
| Back / Forward | `Alt+←` / `Alt+→` | `Cmd+[` / `Cmd+]` | ✅ |
| Reload | `Ctrl+R` / `F5` | `Cmd+R` | ✅ |
| Pin current chat | `Ctrl+D` | `Cmd+D` | ✅ |
| Clip selection | `Ctrl+Shift+S` | `Cmd+Shift+S` | ✅ |
| Hibernate current tab | `Ctrl+Shift+H` | `Cmd+Shift+H` | ✅ |
| Global search | `Ctrl+Shift+F` | `Cmd+Shift+F` | ✅ |
| Page zoom in / out / reset | `Ctrl+=` / `Ctrl+-` / `Ctrl+0` | `Cmd+=` / `Cmd+-` / `Cmd+0` | ✅ (per tab, persisted) |
| Paste composed prompt into target(s) | `Ctrl+Enter` | `Cmd+Enter` | Composer only |
| Stage prompt to history | `Ctrl+S` | `Cmd+S` | Composer only |
| Copy rendered prompt | `Ctrl+Shift+C` | `Cmd+Shift+C` | Composer only |
| Close overlay, restore focus | `Esc` | `Esc` | Overlay only |

Keyboard shortcut help is a palette command ("Keyboard shortcuts"), so `Ctrl+/` stays free for sites
that use it.

---

## 6. Roadmap

### MVP (v0.1, "daily driver", Windows)

| Milestone | Scope |
|---|---|
| **M0 Spikes** | S1–S4 (§1.6) → seed flags, dispatch modes, memory defaults, go/no-go on the overlay swap |
| **M1 Skeleton** | pnpm monorepo, Electron main + `app://` protocol + Next static export, typed IPC + guard, SQLite + migrations + FTS + seed, security guard + fuses |
| **M2 Views** | ViewManager, slots + bounds sync, single/split, popup + permission + download policies, context menu, input router, UA setting, overlay coordinator, Fallback Engine (all desktop states), preflight for custom URLs |
| **M3 Workspace** | Profiles (partitions + delete with data clear), spaces, folders, tabs (drag reorder), pinned chats, favorites, Memory Guard (background / hibernate / wake, snapshots, meter), restore on restart, reopen closed |
| **M4 Drawer + search** | Composer (templates, `{{vars}}`, stage/copy/paste, history autosave), Context Notes (chat/space/global scopes, CodeMirror + preview), Clips (context menu + `Ctrl+Shift+S`, tags), command palette, global FTS search, internal pages (Prompt Library, Notes, Settings with provider CRUD + re-check) |
| **M5 Hardening** | JSON/Markdown export, backup/restore, shortcut editor, accessibility pass (rail/tab list as ARIA tree, focus order), NSIS installer, Playwright e2e against a local fake-provider fixture with hidden windows (nothing pops up on your screen) |

**Out of scope for the MVP, on purpose:** provider APIs and keys, transcript sync, auto-send or any
automation, multi-window workspaces, cloud sync.

### Phase 2

* **Option B:** a web build (Dexie `IDataClient`, `IframeViewHost`, `/api/preflight`) plus an MV3
  companion extension (tab groups, active URL/title sync, user-triggered selection clipping).
* **Tauri adapter** evaluation; macOS and Linux builds, with passkey and sign-in matrices per OS.
* **Layout:** grid layouts (3–4 panes), multi-window workspaces, dragging tabs across windows and spaces.
* **Broadcast compose:** one prompt to N panes with per-pane variable overrides, and a side-by-side
  clip comparison view.
* **Local AI discovery** on request: probe loopback ports for Open WebUI and Ollama front-ends, plus
  health badges.
* **Security:** SQLCipher + an app lock (Windows Hello); opt-in signed auto-update.
* **Your own sync:** scheduled export to a folder you choose. We run no service.
* **Knowledge:** clip ↔ note backlinks, templates as shareable `.md` files, a theme editor.

---

## 7. Decisions needed before Stage 2

1. **Runtime:** Electron (recommended), Tauri, or Option B first?
2. **Schema sign-off**, especially:
   * one partition **per profile**, shared across providers, with a per-tab "isolated" option;
   * tags stored as JSON arrays (no tag table);
   * snapshots on by default;
   * pinned chats unique per (profile, chat).
3. **Where the code lives:** `ai-command-center/` in this repo (current branch), or a new repository.
4. **MVP platform:** Windows only first (recommended), or cross-platform from day one.

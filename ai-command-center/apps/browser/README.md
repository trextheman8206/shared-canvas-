# AI Command Center Browser

A real Chromium browser with AI Command Center built in. It's Google's official open-source
Chromium build, unchanged, plus a built-in extension that adds the AI side panel and new-tab page.

Because it's a real Chromium and not a browser built into an app, sites treat it like Chrome:
- Google sign-in works.
- Passkeys and Windows Hello work.
- Saved passwords, bookmarks, history, downloads and other extensions all work.

## What it adds

- **New tab page:** a search/address box, one-click tiles for every AI (Gemini, Copilot,
  Claude, Venice, HuggingChat, Perplexity, Character.AI, ChatGPT, NotebookLM, Recall, Arena, and
  your own), your pinned chats and your recent clips.
  - An AI that's already open is switched to rather than opened again. Ctrl+click opens another.
  - **Add an AI (the "+" bubble):** type an AI's name and pick it; it's added at once. The list
    (`src/shared/directory.ts`) holds only AI tools and sites whose built-in AI is the point
    (Canva, Gamma, Notion AI…). For anything else, paste its address: a page on this PC is
    added as is; a website is read once (Chromium asks your OK for that site) and added if it
    looks like an AI tool.
- **Several accounts on one site, in the same tab:** the picker at the top of the panel (always
  visible) says which of your accounts the site in this tab uses. *+ Add another … account* saves
  your current sign-in and signs the site out here, so you can sign in with the other one; after that,
  switching is one click and reloads that site's tabs.
  - Switching saves the site's cookies and its open pages' local storage for the account you leave
    and puts back the other account's. The launcher (`launcher/Sessions.cs`) keeps them encrypted
    with Windows' per-user protection (DPAPI) in `<User Data>\acc-sessions`, never in the
    extension's storage. Chromium asks once per site before the panel may touch its cookies.
  - Google sites share one sign-in (Gemini, NotebookLM…), as do ChatGPT/OpenAI and Microsoft
    (Copilot, live.com).
- **Separate browser profiles** (Settings): Main, Account 2… as whole separate browsers, each in
  its own window.
  - Notes and clips are kept per account.
  - The launcher (`launcher/Accounts.cs`) does this as the extension's native messaging helper
    `com.aicommandcenter.browser`, and registers itself each time the browser starts.
- **Move a chat:** *Save whole chat* downloads the conversation on the page as Markdown.
  *Continue this chat in…* opens (or switches to) another AI and pastes the chat into its message
  box, ready for you to send.
- **AI Command Center side panel** (toolbar button or Ctrl+Shift+K):
  - **AIs:** open any AI, pin the chat you're on, save the selection, and add your own AI
    (Open WebUI, a local server).
  - **Composer:** prompts with `{{fill-in}}` fields. *Paste into page* puts the prompt in the
    chat box of the page you're on and never presses Enter. Ctrl+Shift+. opens it.
  - **Notes:** Markdown notes kept with each chat, plus general notes.
  - **Clips:** right-click selected text → *Save selection to Clips*, or press Ctrl+Shift+S.
    Bold, lists, tables and code are kept as Markdown. Clips have tags, notes and stars.
  - **Prompts:** your prompt library. **Search:** across notes, clips, prompts and history.
  - **Settings:** export or import JSON (exports from the desktop app import too), which Quiet
    Post address sign-ins use, the panel's side (left or right), the new-tab search engine, and
    keyboard shortcuts.
- **Datasets:** *Add to dataset* (under a chat) reads the chat as turns (you / the AI) on
  ChatGPT, Gemini, Claude, Copilot, HuggingChat and Perplexity, and keeps them as Markdown. The
  Datasets tab downloads each dataset as JSONL in the usual chat format for fine-tuning
  (`{"messages":[{"role":"user",…},{"role":"assistant",…}]}`) or saves it to the cloud pool.
  - **Files for NotebookLM and Recall:** a dataset exports as PDF, TXT or Markdown, split into
    files sized for the tool, to Downloads or the cloud pool. The PDFs are made by the bundled
    Chromium (headless, its own throwaway profile), so every language and code block prints.
    - NotebookLM: 100,000 words per file suggested. Its limit is 500,000 words per source and
      50 sources per free notebook.
    - Recall: 20,000 words per file suggested, because it makes one summary card per item. Its
      PDFs can be up to 2,000 pages.
    - The panel shows how many files you'll get as you change the words per file.
  - **Whole chat histories:** import each AI's own data export:
    - ChatGPT and Claude: `conversations.json` or the emailed .zip.
    - Gemini: Google Takeout's `MyActivity.json`.
    - Claude Code: a session `.jsonl`.

    Code is kept: Claude artifacts, ChatGPT canvas, and Claude Code's file writes and edits.
    The app doesn't crawl chat sites itself (their terms forbid automated extraction).
- **Code Hub** (`hub.html`, "Open the Code Hub" on the AIs tab): a GitHub-like view of projects
  kept in the cloud pool under `AI Command Center/Code/`.
  - It shows folders, files with colours and line numbers, the README, and the git commits that
    touch the project's folder.
  - *Add* copies a project folder from this PC. It skips `node_modules`, `.git` and build
    output, and goes to the biggest account with room. Add it again to update it.
  - A dataset's *Code to Code Hub* saves every code block from its chats as a project.
- **Cloud pool** (Settings → Cloud pool, `launcher/Cloud.cs`, needs [rclone](https://rclone.org)):
  OneDrive, Dropbox, Google Drive, pCloud, Box and Mega accounts, plus Google Drive for desktop's drive,
  used as one space.
  - Accounts are ordered biggest first. Files the app saves (datasets, and finished downloads when
    *Move finished downloads* is on) go to the first account with room, under
    `AI Command Center/`, so the biggest fills first, then the next.
  - Adding an account runs `rclone authorize` and opens its sign-in page in a **private window**, so
    the site asks which account instead of reusing the browser's sign-in. The launcher then saves the
    account in `<User Data>\acc-rclone.conf`. A OneDrive that's already added is refused.
  - Mega has no sign-in page for apps: the panel takes its email and password. The launcher passes
    the password to `rclone obscure` on its input, and rclone checks the sign-in before it's kept.
  - Each cloud tile keeps its own browser sign-in (same-tab account switching). The first time a
    tile's sign-in is ambiguous, the panel asks which one it is.
  - With [WinFsp](https://winfsp.dev), *Turn on* shows all accounts together as one drive (an rclone
    union mount, "AI Cloud Pool"). It comes back when the browser starts.
  - The Search tab's *Search my clouds* looks for file names in every account.
- **AI control** (Settings → AI control, off unless you switch it on, `launcher/Bridge.cs`): AI
  tools on this PC can use the browser. Gemini CLI and the Claude desktop app are both free.
  - They run `AI Command Center Browser.exe --mcp`, an MCP server with the tools `list_tabs`,
    `open_url`, `read_page`, `click`, `type`, `scroll`, `go_back`, `switch_tab`, `close_tab` and
    `screenshot`.
  - It reaches the browser through a named pipe that only your Windows account can open. The pipe
    exists only while the switch is on, and the extension does the work with its own APIs; no
    debugging port is opened.
  - Browser and extension pages, password fields and card fields are refused. The toolbar button
    shows "AI" while it's on, and Settings lists what was done.
  - To connect a tool, add it to its MCP settings (`claude_desktop_config.json` or
    `~/.gemini/settings.json`):
    `"ai-command-center-browser": { "command": "<install folder>\\AI Command Center Browser.exe", "args": ["--mcp"] }`.
- **Ad blocker:** [uBlock Origin Lite](https://github.com/uBlockOrigin/uBOL-home) (the Manifest V3
  uBlock Origin, GPL-3.0) ships with the browser and runs on every site. Its settings are in its
  own toolbar button.
  - `scripts/fetch-ublock.mjs` downloads the official release into `.ublock/` (not committed).
  - `package.mjs` copies it to `release/app/ublock`. The folder name is fixed so its id and settings
    survive updates.
  - The launcher loads it next to the app's extension.
  - It blocks ad requests outright, and swaps scripts that pages expect (like Google's ad script)
    for harmless stand-ins. No blocker catches every ad (YouTube keeps changing how it serves them).
- **Your other browsers** (AIs tab, `launcher/Browsers.cs`): the browsers on this PC, found the
  way Windows lists them (`Clients\StartMenuInternet`) plus Tor Browser's usual folders and
  shortcut. Click one to open the page you're on in it, or right-click a link or page → *Open in
  another browser*. For popular browsers you don't have, *Get* opens their official download page.
- **If Chromium switches the panel off in an account:** since Chrome 133, an extension registered
  as "unpacked" only runs while that profile's developer mode is on, a protected setting only you
  can change. At each start the launcher checks (read-only) for an account where Chromium switched
  AI Command Center off. If it finds one, it opens that account's Extensions page with a note:
  turn on Developer mode, then switch AI Command Center on, once.
- **Panel left or right:** the ⇆ button at the top of the panel (or Settings → Panel side).
  Chromium only changes the side while it's closed, so the launcher (`launcher/PanelSide.cs`)
  remembers the choice in `<User Data>\acc-ui.json`, exits the browser with Chromium's own Exit
  command (which keeps every window and tab), writes `side_panel.is_right_aligned` into each
  account, and starts it again with `--restore-last-session`. It also applies the choice at
  every cold start.

- **Sign in with Quiet Post:** on a site's "continue with email" page, the panel fills in your
  Quiet Post address instead of Gmail. When Quiet Post gets the sign-in email, the panel shows the
  code (or link) with a *Paste code* button. It never submits the form.
  - The two apps talk through Chromium native messaging: Quiet Post registers
    `com.quietpost.signin`, and only this extension may start it. No network port, no password.
  - Quiet Post shares only recent sign-in codes and links, never whole emails. The protocol is in
    `src/shared/quietpost.ts`.

Everything stays on this PC in the extension's own storage. The extension only touches a page
when you ask it to (paste a prompt, save a selection).

## Build, test, install

```powershell
npm run fetch-chromium -w @acc/browser   # Google's newest Chromium build into apps/browser/.chromium
npm run browser:e2e                      # builds, then tests the real Chromium headless
npm run browser:install                  # builds, packages and installs for this Windows user
```

Install puts the app in `%LOCALAPPDATA%\Programs\AI Command Center Browser` and adds Start menu
and desktop shortcuts, an *Update AI Command Center Browser* shortcut, and an entry in
Settings → Apps. Your browsing data lives in `%LOCALAPPDATA%\AI Command Center Browser\User Data`
and is kept when you reinstall or uninstall.

The launcher (`launcher/Launcher.cs`) is compiled with the C# compiler that ships with Windows. It
starts Chromium with that profile folder and the built-in extension. It also sets Chromium's
"no Google API keys" variables, which hides the warning bar; website sign-in doesn't use those
keys.

## Things to know

- **Updates:** Chromium builds don't update themselves. Run *Update AI Command Center Browser*
  from the Start menu now and then: it fetches Google's newest build and swaps it in (close the
  browser first).
- **Branding:** the installer puts the AI Command Center icon into the browser's `chrome.exe`, so
  its window and taskbar button show it. The launcher's `--apply-icon` mode does this, and the
  updater does it again after each update. The About page still says "Chromium": changing that
  needs a build of Chromium from source (100+ GB of disk and hours of compiling).
- **Media:** Chromium builds lack some licensed media codecs and DRM (Widevine), so a few audio or
  video features on some sites may not play.
- **Chrome sync:** signing in to the browser itself (sync) isn't available. Signing in to
  websites, Google's included, works normally.

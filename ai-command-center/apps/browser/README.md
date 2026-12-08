# AI Command Center Browser

A real Chromium browser with AI Command Center built in. It's Google's official open-source
Chromium build, unchanged, plus a built-in extension that adds the AI side panel and new-tab page.

Because it's a real Chromium and not a browser built into an app, sites treat it like Chrome:
- Google sign-in works.
- Passkeys and Windows Hello work.
- Saved passwords, bookmarks, history, downloads and other extensions all work.

## What it adds

- **New tab page:** a search/address box, one-click tiles for every AI (Gemini, Copilot,
  Claude, Venice, HuggingChat, Perplexity, Character.AI, ChatGPT, and your own), your pinned
  chats and your recent clips.
- **AI Command Center side panel** (toolbar button or Ctrl+Shift+K):
  - **AIs:** open any AI, pin the chat you're on, save the selection, and add your own AI
    (Open WebUI, a local server).
  - **Composer:** prompts with `{{fill-in}}` fields. *Paste into page* puts the prompt in the
    chat box of the page you're on and never presses Enter. Ctrl+Shift+. opens it.
  - **Notes:** Markdown notes kept with each chat, plus general notes.
  - **Clips:** right-click selected text → *Save selection to Clips*, or press Ctrl+Shift+S.
    Bold, lists, tables and code are kept as Markdown. Clips have tags, notes and stars.
  - **Prompts:** your prompt library. **Search:** across notes, clips, prompts and history.
  - **Settings:** export or import JSON (exports from the desktop app import too), the new-tab
    search engine, and keyboard shortcuts.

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

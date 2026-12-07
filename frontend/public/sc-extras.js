// Shared Canvas extras, added without rebuilding the app bundle (its React source isn't in this folder).
//  • More menu → "Google Colab" opens the Colab panel inside the app, already signed in (no /colab needed).
//  • Settings → "Google Colab and Hugging Face" section: save the read/write tokens from hidden fields, see their status.
// Tokens are only sent to this app's own /api/colab/hf-token (stored DPAPI-encrypted) and are never shown again.
(() => {
  if (window.__scExtras) return;
  window.__scExtras = true;

  const MENU_ITEM = "flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm text-zinc-900 hover:bg-zinc-100 focus-visible:bg-zinc-100 dark:text-zinc-50 dark:hover:bg-zinc-700 dark:focus-visible:bg-zinc-700";
  const INPUT = "w-full rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm outline-none focus:border-accent dark:border-zinc-700 dark:bg-zinc-950";
  const BUTTON = "rounded-md border border-zinc-300 px-3 py-1.5 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800";
  const CLOUD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" style="display:inline-block;flex-shrink:0;width:1.1em;height:1.1em;vertical-align:-0.18em" aria-hidden="true"><path d="M7 18h10a4 4 0 0 0 .6-7.95A6 6 0 0 0 6.1 9.2 4.5 4.5 0 0 0 7 18z"/></svg>';
  const TOKEN = /^hf_[A-Za-z0-9]{20,200}$/;

  // -- the Colab panel, inside the app ------------------------------------------------------------------------------
  function openColab() {
    if (document.getElementById("sc-colab-overlay")) return;
    const wrap = document.createElement("div");
    wrap.id = "sc-colab-overlay";
    wrap.setAttribute("role", "dialog");
    wrap.setAttribute("aria-label", "Google Colab panel");
    wrap.style.cssText = "position:fixed;inset:0;z-index:2000;display:flex;flex-direction:column;background:#030d2e";
    const bar = document.createElement("div");
    bar.style.cssText = "display:flex;align-items:center;gap:8px;padding:6px 10px;background:#0a1640;color:#e6edff;font:600 14px system-ui;border-bottom:1px solid #22336b";
    bar.innerHTML = `${CLOUD}<span>Google Colab</span>`;
    const close = document.createElement("button");
    close.textContent = "✕ Close";
    close.title = "Back to Shared Canvas (Esc)";
    close.style.cssText = "margin-left:auto;padding:4px 12px;border-radius:7px;border:1px solid #33458a;background:#13204d;color:#e6edff;cursor:pointer;font:600 13px system-ui";
    const frame = document.createElement("iframe");
    frame.src = "/colab";
    frame.title = "Google Colab panel";
    frame.style.cssText = "flex:1;border:0;width:100%;background:#030d2e";
    const done = () => { wrap.remove(); document.removeEventListener("keydown", onKey, true); refreshSettings(); };
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); done(); } };
    close.onclick = done;
    bar.append(close);
    wrap.append(bar, frame);
    document.body.append(wrap);
    document.addEventListener("keydown", onKey, true);
    close.focus();
  }
  window.scOpenColab = openColab;

  function addToMoreMenu(menu) {
    if (menu.querySelector("[data-sc-colab]")) return;
    const item = document.createElement("button");
    item.type = "button";
    item.setAttribute("role", "menuitem");
    item.dataset.scColab = "1";
    item.className = MENU_ITEM;
    item.title = "Run models and your own Sorrel on your Google Colab GPU";
    item.setAttribute("aria-label", "Google Colab");
    item.innerHTML = `${CLOUD} Google Colab`;
    item.onclick = () => {
      document.querySelector('button[aria-haspopup="menu"][aria-expanded="true"]')?.click();  // close the menu
      openColab();
    };
    // Above "Show/Hide canvas state", else before the divider, else at the end.
    const items = [...menu.querySelectorAll('[role="menuitem"]')];
    const anchor = items.find((b) => /canvas state/i.test(b.textContent)) || menu.querySelector(".my-1.border-t");
    anchor ? menu.insertBefore(item, anchor) : menu.append(item);
  }

  // -- Settings: tokens ---------------------------------------------------------------------------------------------
  let settingsBox = null;
  async function colabStatus() {
    const r = await fetch("/api/colab", { cache: "no-store", credentials: "same-origin" });
    if (!r.ok) throw new Error(r.status === 401 ? "signed out" : `HTTP ${r.status}`);
    return (await r.json()).credentials || {};
  }
  async function refreshSettings() {
    if (!settingsBox || !settingsBox.isConnected) return;
    const line = settingsBox.querySelector("[data-sc-status]");
    try {
      const c = await colabStatus();
      line.textContent = `Read token: ${c.hf_read_token ? "saved ✓" : "missing"} · Write token: ${c.hf_write_token ? "saved ✓" : "not saved"} · Google: ${c.signed_in ? "signed in" : "not signed in"}`;
    } catch (e) {
      line.textContent = e.message === "signed out" ? "Sign in to Shared Canvas again to see this." : "Colab isn't available here.";
    }
  }
  function tokenRow(kind) {
    const label = kind === "read" ? "Read token" : "Write token";
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:8px;align-items:center;margin-top:6px";
    const input = document.createElement("input");
    input.type = "password";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.className = INPUT;
    input.placeholder = kind === "read" ? "Hugging Face read-only token (hf_…)" : "Hugging Face write token (hf_…), for training/experiments";
    input.setAttribute("aria-label", `Hugging Face ${label.toLowerCase()}`);
    const save = document.createElement("button");
    save.type = "button";
    save.className = BUTTON;
    save.style.whiteSpace = "nowrap";
    save.textContent = `Save ${label.toLowerCase()}`;
    save.onclick = async () => {
      const msg = settingsBox.querySelector("[data-sc-msg]");
      const token = input.value.replace(/\s+/g, "");
      msg.style.color = "#ef4444";
      if (!token) { msg.textContent = `Paste your ${label.toLowerCase()} first.`; input.focus(); return; }
      if (!TOKEN.test(token)) {
        msg.textContent = "That isn't a Hugging Face token: it starts with hf_ and is about 37 letters and numbers. The token's name (like sorrel-read) won't work.";
        return;
      }
      save.disabled = true; msg.style.color = ""; msg.textContent = "Saving…";
      try {
        const r = await fetch("/api/colab/hf-token", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind, token }) });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          const d = data.detail;
          throw new Error(r.status === 401 ? "Shared Canvas signed you out. Press F5, sign in, and paste it again."
            : (typeof d === "string" ? d : d?.error) || `HTTP ${r.status}`);
        }
        const saved = kind === "read" ? data.credentials?.hf_read_token : data.credentials?.hf_write_token;
        input.value = "";
        msg.style.color = saved ? "#10b981" : "#ef4444";
        msg.textContent = saved ? `✓ ${label} saved.` : `${label} didn't save. Try again.`;
        refreshSettings();
      } catch (e) {
        msg.style.color = "#ef4444";
        msg.textContent = `${label} wasn't saved: ${e.message}`;
      } finally { save.disabled = false; }
    };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") save.click(); });
    row.append(input, save);
    return row;
  }
  function addToSettings(before) {
    const parent = before.parentElement;
    if (!parent || parent.querySelector("[data-sc-colab-settings]")) return;
    const section = document.createElement("section");
    section.className = "mb-6";
    section.dataset.scColabSettings = "1";
    section.innerHTML = '<h3 class="text-sm font-semibold">Google Colab and Hugging Face</h3>'
      + '<p class="mb-2 text-xs text-zinc-500">Tokens are stored encrypted on this laptop and never shown again. The read token lets Colab download your models; the write token lets training save new versions.</p>'
      + '<div class="text-xs text-zinc-500" data-sc-status>Checking…</div>';
    section.append(tokenRow("read"), tokenRow("write"));
    const msg = document.createElement("div");
    msg.dataset.scMsg = "1";
    msg.setAttribute("role", "status");
    msg.style.cssText = "margin-top:6px;font-size:13px;font-weight:600";
    const open = document.createElement("button");
    open.type = "button";
    open.className = BUTTON;
    open.style.marginTop = "8px";
    open.innerHTML = `${CLOUD} Open the Google Colab panel`;
    open.onclick = openColab;
    section.append(msg, open);
    parent.insertBefore(section, before);
    settingsBox = section;
    refreshSettings();
  }

  // -- suggestions while you type, and ⚡ one-shot actions ----------------------------------------------------------------
  // A small card just above the chat box (outside the app's own page, so nothing it draws is touched), with its own
  // styles, so it reads clearly on top of the chat in light and dark mode.
  //   ⚡ row   a complete simple request, done straight away without the AI: click it, or Ctrl+Enter
  //   chips   ways to finish what you're typing: click one, or ↓ ↑ to choose and Tab to fill it in
  //   Enter still sends to the AI as always; Esc hides the card until you type again.
  const INTENT_CSS = `
#sc-intent{--bg:#ffffff;--fg:#18181b;--muted:#52525b;--line:#e4e4e7;--chip:#f4f4f5;--chip-hover:#e4e4e7;--pick:#2563eb;--pick-soft:#dbeafe;
  --ok:#15803d;--ok-soft:#dcfce7;--bad:#b91c1c;--bad-soft:#fee2e2;--kbd:#f4f4f5;
  position:fixed;z-index:1500;box-sizing:border-box;max-width:760px;background:var(--bg);color:var(--fg);border:1px solid var(--line);
  border-radius:14px;box-shadow:0 10px 30px rgba(0,0,0,.18),0 2px 6px rgba(0,0,0,.08);padding:8px;font:14px/1.35 system-ui,-apple-system,"Segoe UI",sans-serif;
  display:flex;flex-direction:column;gap:6px;animation:sc-in .12s ease-out}
html.dark #sc-intent{--bg:#18181b;--fg:#f4f4f5;--muted:#a1a1aa;--line:#3f3f46;--chip:#27272a;--chip-hover:#3f3f46;--pick:#60a5fa;--pick-soft:#1e3a5f;
  --ok:#4ade80;--ok-soft:#14532d;--bad:#f87171;--bad-soft:#450a0a;--kbd:#27272a;box-shadow:0 10px 30px rgba(0,0,0,.55)}
#sc-intent[hidden]{display:none}
@keyframes sc-in{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){#sc-intent{animation:none}}
#sc-intent button{font:inherit;color:inherit;cursor:pointer}
#sc-intent .do{display:flex;align-items:center;gap:10px;width:100%;text-align:left;border:1px solid var(--pick);background:var(--pick-soft);border-radius:10px;padding:8px 10px}
#sc-intent .do:hover{filter:brightness(1.04)}
#sc-intent .do .bolt{display:grid;place-items:center;width:28px;height:28px;border-radius:8px;background:var(--pick);color:#fff;font-size:15px;flex:none}
#sc-intent .do .what{flex:1;min-width:0}
#sc-intent .do b{display:block;font-size:12px;font-weight:600;color:var(--pick);text-transform:uppercase;letter-spacing:.04em}
#sc-intent .do span.say{display:block;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#sc-intent .chips{display:flex;flex-wrap:wrap;gap:6px}
#sc-intent .chip{display:inline-flex;align-items:center;gap:6px;max-width:100%;border:1px solid var(--line);background:var(--chip);border-radius:999px;padding:5px 12px;font-size:13.5px}
#sc-intent .chip:hover{background:var(--chip-hover)}
#sc-intent .chip.on{border-color:var(--pick);box-shadow:0 0 0 2px var(--pick-soft)}
#sc-intent .chip .t{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#sc-intent .tag{font-size:11px;font-weight:600;border-radius:999px;padding:1px 7px;background:var(--bg);color:var(--muted);border:1px solid var(--line);white-space:nowrap}
#sc-intent .foot{display:flex;flex-wrap:wrap;gap:4px 12px;color:var(--muted);font-size:12px;padding:0 4px}
#sc-intent kbd{font:600 11px ui-monospace,Consolas,monospace;background:var(--kbd);border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;padding:0 5px;color:var(--fg)}
#sc-intent .note{display:flex;align-items:flex-start;gap:10px;border-radius:10px;padding:8px 10px}
#sc-intent .note.ok{background:var(--ok-soft)}#sc-intent .note.bad{background:var(--bad-soft)}#sc-intent .note.busy{background:var(--chip)}
#sc-intent .note .mark{font-weight:700;flex:none}
#sc-intent .note.ok .mark{color:var(--ok)}#sc-intent .note.bad .mark{color:var(--bad)}
#sc-intent .note .msg{flex:1;min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
#sc-intent .note .msg small{display:block;color:var(--muted);margin-top:2px}
#sc-intent .x{border:0;background:none;color:var(--muted);font-size:16px;line-height:1;padding:0 2px}
#sc-intent button:focus-visible{outline:2px solid var(--pick);outline-offset:2px}`;
  const TAGS = { yours: "★ Yours", guess: "✨ Guess", mcp: "🔌 MCP" };
  let intentBar = null, intentBox = null, intentNow = { chips: [], ready: null }, intentAsk = null, intentTimer = null;
  let intentNote = null, intentPick = 0, intentHidden = false;

  function setBoxText(box, text) {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(box, text);
    box.dispatchEvent(new Event("input", { bubbles: true }));
    box.focus();
    box.setSelectionRange(text.length, text.length);
  }
  function placeBar() {
    if (!intentBar || !intentBox || !intentBox.isConnected) return;
    const r = (intentBox.form || intentBox).getBoundingClientRect();
    intentBar.style.left = `${Math.max(8, r.left)}px`;
    intentBar.style.width = `${Math.min(r.width, window.innerWidth - 16)}px`;
    intentBar.style.bottom = `${window.innerHeight - r.top + 8}px`;
  }
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const keepFocus = (b) => { b.type = "button"; b.onmousedown = (e) => e.preventDefault(); return b; };  // typing stays in the chat box

  function drawIntent() {
    if (!intentBar) {
      if (!document.getElementById("sc-intent-css")) { const s = el("style"); s.id = "sc-intent-css"; s.textContent = INTENT_CSS; document.head.append(s); }
      intentBar = el("div");
      intentBar.id = "sc-intent";
      intentBar.setAttribute("aria-label", "Suggestions for what you're typing");
      intentBar.setAttribute("role", "region");
      document.body.append(intentBar);
      window.addEventListener("resize", placeBar);
    }
    const { chips, ready } = intentNow;
    const show = !intentHidden && (ready || chips.length);
    intentBar.replaceChildren();
    if (intentNote) {
      const n = el("div", `note ${intentNote.kind}`);
      n.setAttribute("role", "status");
      n.setAttribute("aria-live", "polite");
      const msg = el("div", "msg", intentNote.text);
      if (intentNote.detail) msg.append(el("small", "", intentNote.detail));
      n.append(el("span", "mark", { ok: "✓", bad: "⚠", busy: "…" }[intentNote.kind]), msg);
      if (intentNote.kind !== "busy") {
        const x = keepFocus(el("button", "x", "×"));
        x.setAttribute("aria-label", "Close");
        x.onclick = () => { intentNote = null; drawIntent(); };
        n.append(x);
      }
      intentBar.append(n);
    }
    if (show) {
      if (ready) {
        const b = keepFocus(el("button", "do"));
        b.title = "Does it straight away, without the AI";
        const what = el("span", "what");
        what.append(el("b", "", "Do it now"), el("span", "say", ready.say));
        const key = el("kbd", "", "Ctrl+Enter");
        b.append(el("span", "bolt", "⚡"), what, key);
        b.onclick = runIntent;
        intentBar.append(b);
      }
      if (chips.length) {
        intentPick = Math.min(intentPick, chips.length - 1);
        const row = el("div", "chips");
        row.setAttribute("role", "listbox");
        row.setAttribute("aria-label", "Ways to finish it");
        chips.forEach((c, i) => {
          const b = keepFocus(el("button", `chip${i === intentPick ? " on" : ""}`));
          b.setAttribute("role", "option");
          b.setAttribute("aria-selected", String(i === intentPick));
          b.title = c.about ? `${c.text}\n${c.about}` : c.text;
          b.append(el("span", "t", c.label));
          const kind = c.yours ? "yours" : c.guess ? "guess" : c.mcp ? "mcp" : null;
          if (kind) b.append(el("span", "tag", TAGS[kind]));
          b.onclick = () => takeChip(c);
          row.append(b);
        });
        intentBar.append(row);
      }
      const foot = el("div", "foot");
      const hint = (keys, words) => { const s = el("span"); keys.forEach((k) => s.append(el("kbd", "", k), " ")); s.append(words); foot.append(s); };
      if (chips.length) { hint(["Tab"], "fill in"); if (chips.length > 1) hint(["↓", "↑"], "choose"); }
      if (ready) hint(["Ctrl+Enter"], "do it now");
      hint(["Enter"], "send to the AI");
      hint(["Esc"], "hide");
      intentBar.append(foot);
    }
    intentBar.hidden = !(show || intentNote);
    placeBar();
  }
  function tellUsed(text, kind) {  // kept only on this laptop, to put your usual choices first
    if (!text.trim()) return;
    fetch("/api/intent/used", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, kind }) }).catch(() => {});
  }
  function takeChip(c) {
    intentPick = 0;
    setBoxText(intentBox, c.text);
    tellUsed(c.text, "chip");
  }
  async function forgetHabits() {
    if (!confirm("Forget what Shared Canvas learned about your usual requests? Suggestions go back to the defaults. This can't be undone.")) return;
    try {
      const r = await fetch("/api/intent/habits", { method: "DELETE", credentials: "same-origin" });
      const out = await r.json();
      alert(r.ok ? `Done: forgot ${out.forgot} learned request${out.forgot === 1 ? "" : "s"}.` : "That didn't work.");
    } catch { alert("Couldn't reach the app."); }
  }
  function addForgetToMenu(menu) {
    if (menu.querySelector("[data-sc-forget]")) return;
    const item = document.createElement("button");
    item.type = "button";
    item.setAttribute("role", "menuitem");
    item.dataset.scForget = "1";
    item.className = MENU_ITEM;
    item.title = "Suggestions above the chat box learn from what you use, on this laptop only. This wipes that.";
    item.textContent = "★ Forget my suggestions";
    item.onclick = () => { document.querySelector('button[aria-haspopup="menu"][aria-expanded="true"]')?.click(); forgetHabits(); };
    const items = [...menu.querySelectorAll('[role="menuitem"]')];
    const anchor = items.find((b) => /canvas state/i.test(b.textContent)) || menu.querySelector(".my-1.border-t");
    anchor ? menu.insertBefore(item, anchor) : menu.append(item);
  }
  async function askIntent() {
    const text = intentBox.value;
    intentAsk?.abort();
    if (!text.trim()) { intentNow = { chips: [], ready: null }; drawIntent(); return; }
    intentAsk = new AbortController();
    try {
      const r = await fetch(`/api/intent/suggest?text=${encodeURIComponent(text)}`, { credentials: "same-origin", signal: intentAsk.signal });
      if (!r.ok) return;
      const next = await r.json();
      if (JSON.stringify(next.chips) !== JSON.stringify(intentNow.chips)) intentPick = 0;
      intentNow = next;
      if (intentNote && intentNote.kind !== "busy") intentNote = null;  // typing again clears the last result
      drawIntent();
    } catch { /* a newer letter replaced this ask */ }
  }
  async function runIntent() {
    const ready = intentNow.ready;
    if (!ready || !intentBox) return;
    const text = intentBox.value;
    intentNote = { kind: "busy", text: `${ready.say}…` };
    intentNow = { chips: [], ready: null };
    drawIntent();
    try {
      const r = await fetch("/api/intent/run", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
      const out = await r.json().catch(() => ({}));
      if (out.ok) { setBoxText(intentBox, ""); intentNote = { kind: "ok", text: out.did, detail: out.result || "" }; }
      else intentNote = { kind: "bad", text: out.error || out.result || "That didn't work.", detail: "Press Enter to send it to the AI instead." };
    } catch { intentNote = { kind: "bad", text: "Couldn't reach Shared Canvas." }; }
    drawIntent();
    clearTimeout(intentTimer);
    intentTimer = setTimeout(() => { intentNote = null; drawIntent(); }, intentNote.kind === "ok" ? 6000 : 12000);
  }
  function watchChatBox(box) {
    if (box.dataset.scIntent) return;
    box.dataset.scIntent = "1";
    intentBox = box;
    let wait = null;
    box.addEventListener("input", () => { intentHidden = false; clearTimeout(wait); wait = setTimeout(askIntent, 70); });
    box.addEventListener("keydown", (e) => {
      const open = !intentHidden && (intentNow.chips.length || intentNow.ready);
      const atEnd = box.selectionStart === box.value.length;
      const stop = () => { e.preventDefault(); e.stopPropagation(); };
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && intentNow.ready && !intentHidden) {
        stop(); runIntent();
      } else if (e.key === "Tab" && !e.shiftKey && open && intentNow.chips.length && atEnd) {
        stop(); takeChip(intentNow.chips[intentPick] || intentNow.chips[0]);
      } else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && open && intentNow.chips.length > 1 && atEnd && !e.shiftKey) {
        stop();
        intentPick = (intentPick + (e.key === "ArrowDown" ? 1 : -1) + intentNow.chips.length) % intentNow.chips.length;
        drawIntent();
      } else if (e.key === "Escape" && (open || intentNote)) {
        stop(); intentHidden = true; intentNote = null; drawIntent();
      } else if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        tellUsed(box.value, "sent");  // sent to the AI as usual
        intentNow = { chips: [], ready: null }; intentPick = 0; setTimeout(drawIntent);
      }
    }, true);
    box.addEventListener("blur", () => setTimeout(() => {
      if (document.activeElement !== box && (!intentNote || intentNote.kind !== "busy")) { intentNow = { chips: [], ready: null }; drawIntent(); }
    }, 150));
  }

  // -- Settings: GitHub token (for the AI's github tool) -------------------------------------------------------------
  function addGithubToSettings(before) {
    const parent = before.parentElement;
    if (!parent || parent.querySelector("[data-sc-github]")) return;
    const section = document.createElement("section");
    section.className = "mb-6";
    section.dataset.scGithub = "1";
    section.innerHTML = '<h3 class="text-sm font-semibold">GitHub</h3>'
      + '<p class="mb-2 text-xs text-zinc-500">Lets the AI use GitHub as you: read repositories, commit files, open issues and pull requests. Every change asks you first. '
      + 'Make a token at github.com → Settings → Developer settings → Personal access tokens (fine-grained: pick the repositories and give Contents, Issues and Pull requests read and write). '
      + 'It\'s stored encrypted on this laptop and never shown again.</p><div class="text-xs text-zinc-500" data-gh-status>Checking…</div>';
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:8px;align-items:center;margin-top:6px";
    const input = document.createElement("input");
    input.type = "password"; input.autocomplete = "off"; input.spellcheck = false; input.className = INPUT;
    input.placeholder = "GitHub token (ghp_… or github_pat_…)";
    input.setAttribute("aria-label", "GitHub token");
    const save = document.createElement("button"), remove = document.createElement("button");
    save.type = remove.type = "button"; save.className = remove.className = BUTTON; save.style.whiteSpace = remove.style.whiteSpace = "nowrap";
    save.textContent = "Save token"; remove.textContent = "Remove";
    const msg = document.createElement("div");
    msg.setAttribute("role", "status");
    msg.style.cssText = "margin-top:6px;font-size:13px;font-weight:600";
    const status = section.querySelector("[data-gh-status]");
    const show = (s) => { status.textContent = !s.token ? "No token saved: the AI can only read public repositories." : s.ok ? `Connected as ${s.login}.` : `Token saved, but GitHub said: ${s.error}`; };
    const send = async (token) => {
      msg.style.color = ""; msg.textContent = token ? "Checking with GitHub…" : "Removing…";
      try {
        const r = await fetch("/api/github/token", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }) });
        const out = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof out.detail === "string" ? out.detail : `HTTP ${r.status}`);
        input.value = ""; show(out);
        msg.style.color = (out.token && out.ok) || !token ? "#10b981" : "#ef4444";
        msg.textContent = !token ? "✓ Removed." : out.ok ? `✓ Saved. Connected as ${out.login}.` : "Saved, but GitHub didn't accept it.";
      } catch (e) { msg.style.color = "#ef4444"; msg.textContent = `Not saved: ${e.message}`; }
    };
    save.onclick = () => { const t = input.value.replace(/\s+/g, ""); if (!t) { msg.style.color = "#ef4444"; msg.textContent = "Paste your token first."; input.focus(); return; } send(t); };
    remove.onclick = () => { if (confirm("Remove the GitHub token from this laptop?")) send(""); };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") save.click(); });
    row.append(input, save, remove);
    section.append(row, msg);
    parent.insertBefore(section, before);
    fetch("/api/github", { credentials: "same-origin", cache: "no-store" }).then((r) => r.json()).then(show).catch(() => { status.textContent = "Couldn't check."; });
  }

  // -- AI tools: switches only the person can change ----------------------------------------------------------------
  function addToolSwitchesToSettings(before) {
    const parent = before.parentElement;
    if (!parent || parent.querySelector("[data-sc-tool-switches]")) return;
    const section = document.createElement("section");
    section.className = "mb-6";
    section.dataset.scToolSwitches = "1";
    section.innerHTML = '<h3 class="text-sm font-semibold">AI tools</h3>'
      + '<p class="mb-2 text-xs text-zinc-500">Which kinds of tool the AI may use, for every agent and every model, local or not. '
      + 'Only you can change these: the AI can\'t reach this setting, and it can\'t be changed while the AI is using the computer.</p>'
      + '<div data-switch-list style="display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:6px 14px"></div>'
      + '<div role="status" data-switch-msg style="margin-top:6px;font-size:13px;font-weight:600"></div>';
    const list = section.querySelector("[data-switch-list]"), msg = section.querySelector("[data-switch-msg]");
    const show = (groups) => {
      list.textContent = "";
      for (const g of groups) {
        const row = document.createElement("label");
        row.style.cssText = "display:flex;gap:8px;align-items:flex-start;cursor:pointer;padding:4px 0";
        const box = document.createElement("input");
        box.type = "checkbox"; box.checked = g.on; box.style.cssText = "margin-top:3px;width:16px;height:16px;accent-color:#6366f1;flex:none";
        box.setAttribute("aria-label", g.label);
        const text = document.createElement("span");
        text.innerHTML = `<span class="text-sm">${g.label}</span><br><span class="text-xs text-zinc-500">${g.about}</span>`;
        box.onchange = async () => {
          msg.style.color = ""; msg.textContent = "Saving…";
          try {
            const r = await fetch("/api/tool-switches", { method: "POST", credentials: "same-origin",
              headers: { "Content-Type": "application/json", "X-Tool-Switch-Intent": "1" }, body: JSON.stringify({ id: g.id, on: box.checked }) });
            const out = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(typeof out.detail === "string" ? out.detail : `HTTP ${r.status}`);
            show(out.groups); msg.style.color = "#10b981"; msg.textContent = `✓ ${g.label} ${box.checked ? "on" : "off"}.`;
          } catch (e) { box.checked = !box.checked; msg.style.color = "#ef4444"; msg.textContent = `Not changed: ${e.message}`; }
        };
        row.append(box, text);
        list.append(row);
      }
    };
    parent.insertBefore(section, before);
    fetch("/api/tool-switches", { credentials: "same-origin", cache: "no-store" }).then((r) => r.json()).then((d) => show(d.groups || []))
      .catch(() => { msg.textContent = "Couldn't load the switches."; });
  }

  // -- polish: things that should have been this way from the start ------------------------------------------------
  //  • the chat box gets a full-width row of its own (it was squeezed between four buttons, about 170px wide)
  //  • the execution log (a developer view) starts folded; open it once and it stays open
  //  • a clear outline shows which button or menu the keyboard is on
  const POLISH_CSS = `
form.sc-composer{flex-wrap:wrap;row-gap:6px}
form.sc-composer>textarea{order:-1;flex:1 1 100%;min-height:52px;font-size:14px;line-height:1.45}
form.sc-composer>button:last-of-type{margin-left:auto;padding-left:18px;padding-right:18px}
button:focus-visible,select:focus-visible,summary:focus-visible,a:focus-visible{outline:2px solid #6366f1;outline-offset:2px}`;
  function polish(box) {
    if (!document.getElementById("sc-polish-css")) {
      const s = document.createElement("style"); s.id = "sc-polish-css"; s.textContent = POLISH_CSS; document.head.append(s);
    }
    if (box?.form && !box.form.classList.contains("sc-composer")) box.form.classList.add("sc-composer");
    const log = [...document.querySelectorAll("button")].find((b) => /^Execution log/i.test(b.textContent.trim()));
    if (log && !log.dataset.scLog) {
      log.dataset.scLog = "1";
      const open = () => !!log.nextElementSibling && getComputedStyle(log.nextElementSibling).display !== "none";
      if (localStorage.getItem("sc-log-open") !== "1" && open()) log.click();  // folded unless you opened it before
      log.addEventListener("click", () => setTimeout(() => localStorage.setItem("sc-log-open", open() ? "1" : "0"), 50));
    }
  }

  // -- watch the page -----------------------------------------------------------------------------------------------
  function scan() {
    const box = [...document.querySelectorAll("form textarea")].find((t) => /Message the agent|Talk mode|Listening|Turning your voice/.test(t.placeholder || ""));
    polish(box);
    if (box) watchChatBox(box);
    else if (intentBar && intentBox && !intentBox.isConnected) intentBar.hidden = true;
    document.querySelectorAll('div[role="menu"][data-more-menu]').forEach((menu) => { addToMoreMenu(menu); addForgetToMenu(menu); });
    const anchor = [...document.querySelectorAll("section > h3")].find((h) => h.textContent.trim() === "MCP servers and APIs");
    if (anchor) { addToolSwitchesToSettings(anchor.parentElement); addToSettings(anchor.parentElement); addGithubToSettings(anchor.parentElement); }
  }
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; scan(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  scan();
})();

// The UX layer (phone layout, toolbar grouping, keyboard focus): its own file, so it can be changed or removed alone.
(() => { if (document.getElementById("sc-ux-script")) return; const s = document.createElement("script"); s.id = "sc-ux-script"; s.src = "/sc-ux.js"; s.defer = true; document.head.append(s); })();

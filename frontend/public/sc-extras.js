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

  // -- watch the page -----------------------------------------------------------------------------------------------
  function scan() {
    document.querySelectorAll('div[role="menu"][data-more-menu]').forEach(addToMoreMenu);
    const anchor = [...document.querySelectorAll("section > h3")].find((h) => h.textContent.trim() === "MCP servers and APIs");
    if (anchor) addToSettings(anchor.parentElement);
  }
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; scan(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  scan();
})();

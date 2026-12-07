(() => {
"use strict";
/* Staged opt-in sharing UI. Mount only inside the app's signed-in shell. */
const endpoint = "/api/me/chat-shares";
function el(tag, text) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  return node;
}
function button(label, action) {
  const node = el("button", label);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}
async function api(path, method = "GET", data) {
  const response = await fetch(endpoint + path, {
    method, credentials: "same-origin", cache: "no-store",
    headers: { ...(data ? {"Content-Type": "application/json"} : {}),
               ...(method !== "GET" ? {"X-Canvas-Share-Intent": "1"} : {}) },
    ...(data ? {body: JSON.stringify(data)} : {}),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const failure = new Error(typeof body.detail === "string" ? body.detail : "Sharing is unavailable.");
    failure.status = response.status;
    throw failure;
  }
  return body;
}
function privacyText() {
  return el("p", "Chats are private by default. Sharing creates a one-time copy of messages you choose.");
}
function formatDate(timestamp) { return new Date(timestamp * 1000).toLocaleString(); }

function mountGuestSharing(root, currentChatId) {
  const section = el("section"), previewPane = el("div"), existing = el("ul"), status = el("p");
  status.setAttribute("role", "status");
  let activeRequest = 0;
  const preview = button("Preview messages from this chat", async () => {
    const chat = currentChatId();
    if (!chat) { status.textContent = "Open the chat you want to share first."; return; }
    const req = ++activeRequest;
    preview.disabled = true;
    previewPane.replaceChildren();
    status.textContent = "Loading your preview…";
    try {
      const data = await api("/preview", "POST", {chat_id: chat});
      if (req !== activeRequest || chat !== currentChatId()) return;
      const privacy = el("p", data.notice), list = el("ul"), title = el("input");
      title.placeholder = "Optional label the host will see";
      title.setAttribute("aria-label", "Optional share label");
      title.maxLength = 80;
      const selected = new Set();
      const ack = el("input"), ackLabel = el("label");
      ack.type = "checkbox";
      ackLabel.append(ack, " I understand and want to share only the checked messages.");
      const send = button("Share selected text with host", async () => {
        if (chat !== currentChatId() || !ack.checked || !selected.size) return;
        send.disabled = true;
        try {
          await api("/confirm", "POST", {token: data.token, chosen: [...selected], label: title.value, acknowledge: true});
          previewPane.replaceChildren();
          await refresh();
          status.textContent = "Shared with the host. You can revoke access below.";
        } catch (error) {
          status.textContent = error.message;
          update();
        }
      });
      function update() { send.disabled = !ack.checked || !selected.size; }
      ack.addEventListener("change", update);
      data.messages.forEach((message, i) => {
        const entry = el("li"), cap = el("label"), check = el("input"), content = el("p", message.text);
        check.type = "checkbox";
        content.style.whiteSpace = "pre-wrap";
        content.style.overflowWrap = "anywhere";
        check.addEventListener("change", () => { check.checked ? selected.add(i) : selected.delete(i); update(); });
        cap.append(check, message.role === "user" ? " You" : " Assistant", content);
        entry.append(cap); list.append(entry);
      });
      previewPane.append(privacy, el("p", "Select messages individually. The share expires after 7 days."),
        list, title, ackLabel, send, button("Discard preview", () => { ++activeRequest; previewPane.replaceChildren(); }));
      status.textContent = "";
      update();
    } catch (error) {
      if (req === activeRequest) status.textContent = error.message;
    } finally { preview.disabled = false; }
  });
  async function refresh() {
    const data = await api("/mine");
    existing.replaceChildren(...data.shares.map((entry) => {
      const row = el("li", entry.label + " (expires " + formatDate(entry.expires) + ") ");
      const revoke = button("Revoke", async () => {
        if (!window.confirm("Remove the host's access to this shared copy?")) return;
        revoke.disabled = true;
        try { await api("/" + encodeURIComponent(entry.id), "DELETE"); await refresh(); status.textContent = "Access revoked."; }
        catch (error) { status.textContent = error.message; revoke.disabled = false; }
      });
      row.append(revoke); return row;
    }));
    if (!data.shares.length) existing.append(el("li", "No active shares."));
  }
  section.append(el("h2", "Share a copy with the host"), privacyText(), preview, status, previewPane,
    el("h3", "Your shared copies"), existing);
  root.replaceChildren(section);
  refresh().catch((e) => { status.textContent = e.message; });
  return () => { ++activeRequest; root.replaceChildren(); };
}

function mountHostReceived(root, guestId, guestName = "Guest") {
  const section = el("section"), cards = el("div"), status = el("p");
  status.setAttribute("role", "status");
  let mounted = true, generation = 0;
  async function refresh() {
    const id = ++generation;
    // Don't keep an older copy on screen if the network or access check fails.
    cards.replaceChildren();
    status.textContent = "Checking active shares…";
    try {
      const data = await api("/received/" + encodeURIComponent(guestId));
      if (!mounted || id !== generation) return;
      for (const entry of data.shares) {
        if (entry.guest !== guestId) continue;
        const card = el("article");
        card.append(el("h4", entry.label), el("small", "Expires " + formatDate(entry.expires)));
        for (const message of entry.messages) {
          const text = el("p", message.text);
          text.style.whiteSpace = "pre-wrap";
          text.style.overflowWrap = "anywhere";
          card.append(el("strong", message.role === "user" ? guestName : "Assistant"), text);
        }
        cards.append(card);
      }
      status.textContent = cards.childElementCount ? "" : "No active copies shared by this person.";
    } catch (error) {
      if (mounted && id === generation) status.textContent = error.message;
    }
  }
  section.append(el("h3", "Copies shared by " + guestName),
    el("p", "Only messages explicitly shared with you appear here. This is not live chat history."),
    button("Refresh", refresh), status, cards);
  root.replaceChildren(section);
  refresh();
  return () => { mounted = false; root.replaceChildren(); };
}


window.ChatSharing = Object.freeze({ mountGuestSharing, mountHostReceived });

function installShellHooks() {
  const app = document.getElementById("app");
  const chat = app?.querySelector('[data-screen="chat"]');
  if (!app || !chat) return;

  const sheet = el("dialog"), surface = el("div"), title = el("h2", "Chat sharing");
  sheet.className = "settings-card";
  sheet.style.cssText = "width:min(92vw,42rem);max-height:82dvh;overflow:auto;padding:1rem";
  title.id = "canvas-sharing-title";
  sheet.setAttribute("aria-labelledby", title.id);
  const close = button("Close sharing", () => sheet.close());
  close.className = "text-button";
  sheet.append(title, close, surface);
  app.append(sheet);
  let clean = null, version = 0;
  const emptied = () => { ++version; clean?.(); clean = null; surface.replaceChildren(); };
  sheet.addEventListener("close", emptied);
  async function open(render, heading, mode) {
    emptied();
    const current = version;
    title.textContent = heading;
    if (!sheet.open) sheet.showModal();
    const note = el("p", "Checking whether sharing is available…");
    note.setAttribute("role", "status");
    surface.append(note);
    try {
      const capability = await api("/ready");
      if (current !== version || !sheet.open || app.hidden) return;
      if (capability.version !== 1 || capability.mode !== mode) {
        note.textContent = "Chat sharing is not available for this account.";
        return;
      }
      clean = render(surface);
    } catch (error) {
      if (current !== version || !sheet.open) return;
      note.textContent = error.status === 404
        ? "Chat sharing hasn't loaded yet. Restart Shared Canvas to finish the update."
        : error.message;
    }
  }

  const guestAction = button("Share selected messages…", () => {
    if (app.hidden || !app.classList.contains("user-mode")) return;
    open((node) => mountGuestSharing(node, () => window.activeChatId?.()), "Share a chat copy", "guest");
  });
  guestAction.className = "text-button";
  const anchor = chat.querySelector(".chat-agent-row");
  if (anchor) anchor.after(guestAction);
  else chat.prepend(guestAction);
  function applyShell() {
    guestAction.hidden = app.hidden || !app.classList.contains("user-mode");
    if (app.hidden) {
      if (sheet.open) sheet.close();
      emptied();
    }
  }
  new MutationObserver(applyShell).observe(app, {attributes: true, attributeFilter: ["class", "hidden"]});
  applyShell();

  const original = window.addPersonLimits;
  window.addPersonLimits = function (card, user) {
    if (typeof original === "function") original.call(this, card, user);
    if (!/^[a-f0-9]{32}$/.test(user?.user_id || "")) return;
    const action = button("Shared copies", () => {
      if (app.hidden || app.classList.contains("user-mode")) return;
      open((node) => mountHostReceived(node, user.user_id, user.username), "Messages shared with you", "host");
    });
    action.className = "text-button";
    (card.querySelector(".user-actions") || card).append(action);
  };
}
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", installShellHooks, {once: true});
else installShellHooks();

})();


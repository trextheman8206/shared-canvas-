// Everything a person has of their own on the phone: chats and folders, the tool collective and canvas,
// files, the planning step, the thinking level and the background. Works the same for host and users.
(function () {
  const $ = (id) => document.getElementById(id);
  const hub = { chats: { active: null, folders: [], chats: [] }, prefs: { thinking: "medium", plan: false, background: { type: "default" } },
    items: [], attached: [], tool: null, html: null, clientId: null, liveThinking: null, version: 0, isHost: false, bg: null };
  const KIND = { html: "HTML Tool", mcp: "MCP", api: "API" };

  async function api(path, options = {}) {
    const isForm = options.body instanceof FormData;
    const response = await fetch(`/api/me/${path}`, { credentials: "same-origin", ...options,
      ...(options.body && !isForm ? { body: JSON.stringify(options.body), headers: { "Content-Type": "application/json" } } : {}) });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `Server returned ${response.status}`);
    return data;
  }
  const toast = (text) => window.showToast && window.showToast(text);
  const el = (tag, className, text) => { const node = document.createElement(tag); if (className) node.className = className; if (text != null) node.textContent = text; return node; };
  const button = (label, className, onClick) => { const node = el("button", className, label); node.type = "button"; node.onclick = onClick; return node; };
  const fail = (error) => toast(error.message || String(error));
  // An icon in front of a label (icons.js). No name: left as it is.
  const withIcon = (node, name, cls) => { if (name && window.icon) node.prepend(window.icon(name, cls), " "); return node; };

  // -- chats ---------------------------------------------------------------------------------
  function renderChats() {
    const { chats, folders, active } = hub.chats;
    const current = chats.find((c) => c.id === active);
    $("chat-current").textContent = current ? current.title : "Chat";
    if ($("outside-open")) $("outside-open").hidden = !hub.isHost;  // other AI apps on the laptop: the host's alone
    const root = $("chats-list");
    root.replaceChildren();
    const kids = (chat) => chats.filter((c) => c.parent === chat.id);
    const row = (chat, depth = 0) => {
      const line = el("div", `chat-row${chat.id === active ? " active" : ""}`);
      if (depth) line.style.marginLeft = `${Math.min(depth, 3) * 14}px`;
      line.append(withIcon(button(`${depth ? "↳ " : ""}${chat.title}${chat.working ? " · working…" : ""}`, "chat-open", () => { api(`chats/${chat.id}/open`, { method: "POST" }).catch(fail); $("chats-panel").hidden = true; }), chat.ai && "helper"));
      if (!chat.parent) {
        const move = el("select", "chat-move"); move.setAttribute("aria-label", `Move ${chat.title}`);
        [{ id: "", name: "General" }, ...folders].forEach((f) => { const o = el("option", "", f.name); o.value = f.id; move.append(o); });
        move.value = chat.folder || "";
        move.onchange = () => api(`chats/${chat.id}`, { method: "POST", body: { folder: move.value || null } }).catch(fail);
        line.append(move);
      }
      const sub = button("↳", "icon-button", () => { api("chats", { method: "POST", body: { parent: chat.id } }).catch(fail); $("chats-panel").hidden = true; });
      sub.title = "New subchat"; sub.setAttribute("aria-label", `New subchat of ${chat.title}`);
      line.append(sub,
        button("✎", "icon-button", () => { const title = prompt("Chat name", chat.title); if (title && title.trim()) api(`chats/${chat.id}`, { method: "POST", body: { title } }).catch(fail); }),
        button("×", "icon-button danger", () => { if (confirm(`Delete “${chat.title}”?`)) api(`chats/${chat.id}`, { method: "DELETE" }).catch(fail); }));
      return [line, ...kids(chat).flatMap((c) => row(c, depth + 1))];
    };
    root.append(el("p", "eyebrow", "GENERAL CHATS"), ...chats.filter((c) => !c.folder && !c.parent).flatMap((c) => row(c)));
    for (const folder of folders) {
      const head = el("div", "folder-head");
      head.append(withIcon(el("p", "eyebrow", folder.name), "folder"), button("✎", "icon-button", () => { const name = prompt("Folder name", folder.name); if (name && name.trim()) api(`folders/${folder.id}`, { method: "POST", body: { name } }).catch(fail); }),
        button("×", "icon-button danger", () => { if (confirm(`Delete the folder “${folder.name}”? Its chats go back to general chats.`)) api(`folders/${folder.id}`, { method: "DELETE" }).catch(fail); }));
      root.append(head, ...chats.filter((c) => c.folder === folder.id && !c.parent).flatMap((c) => row(c)));
    }
  }
  $("chat-current").onclick = () => { $("chats-panel").hidden = !$("chats-panel").hidden; if (!$("chats-panel").hidden) renderChats(); };
  $("chat-new").onclick = () => { api("chats", { method: "POST", body: {} }).catch(fail); $("chats-panel").hidden = true; };
  // The host: carry on a chat from Claude Code, Codex or Antigravity (linked: it keeps going in that conversation itself).
  async function showOutside() {
    const box = $("outside-chats"); if (!box || !hub.isHost) return;
    box.hidden = !box.hidden; if (box.hidden) return;
    box.replaceChildren(el("p", "muted", "Looking…"));
    let list = [], groups = [];
    try { list = (await api("outside_chats")).chats || []; groups = await fetch("/api/canvas/models", { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : [])); } catch (e) { box.replaceChildren(el("p", "muted", e.message)); return; }
    const brandOf = { claude: "Claude (sign-in)", codex: "ChatGPT (sign-in)", gemini: "Gemini (sign-in)" };
    box.replaceChildren(el("p", "muted", "Link keeps going in that conversation itself (its app shows the new messages). Copy brings its last messages here."));
    for (const item of list.slice(0, 20)) {
      const row = el("div", "store-row");
      row.append(el("b", "", item.title), el("small", "muted", `${item.app} · ${new Date(item.updated * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" })}${item.busy ? " · in use right now" : ""}`));
      const g = groups.find((x) => x.account && x.reachable && x.brand_group === brandOf[item.source]);
      const ai = g ? { provider: g.provider, model: "default" } : null;
      const go = (mode) => async () => { try { await api("chats", { method: "POST", body: { continue: { source: item.source, id: item.id, mode }, ...(ai ? { ai } : {}) } }); box.hidden = true; $("chats-panel").hidden = true; } catch (e) { fail(e); } };
      const actions = el("div", "tool-actions");
      if (item.can_link && ai && !item.busy) actions.append(button("Link", "button", go("link")));
      actions.append(button("Copy in", "button", go("copy")));
      row.append(actions); box.append(row);
    }
  }
  if ($("outside-open")) $("outside-open").onclick = showOutside;
  $("folder-new").onclick = () => { const name = prompt("Folder name"); if (name && name.trim()) api("folders", { method: "POST", body: { name } }).catch(fail); };

  // -- options next to the message box ---------------------------------------------------------
  function renderOptions() {
    $("option-thinking").value = hub.prefs.thinking || "medium";
    $("option-plan").classList.toggle("selected", !!hub.prefs.plan);
    $("option-plan").setAttribute("aria-pressed", String(!!hub.prefs.plan));
    const picker = $("option-tool"), kept = picker.value;
    picker.replaceChildren(Object.assign(el("option", "", "Any tool"), { value: "" }));
    hub.items.filter((i) => i.usable).forEach((i) => { const o = el("option", "", `[${KIND[i.kind]}] ${i.name}`); o.value = i.id; picker.append(o); });
    picker.value = [...picker.options].some((o) => o.value === kept) ? kept : "";
    if (window.renderAiOptions) window.renderAiOptions();
    const chips = $("attached-files");
    chips.replaceChildren(...hub.attached.map((a) => { const chip = el("span", "file-chip", a.name); chip.append(button("×", "chip-x", () => { hub.attached = hub.attached.filter((x) => x.id !== a.id); renderOptions(); })); return chip; }));
  }
  const setPrefs = (changes) => api("prefs", { method: "POST", body: changes }).then((p) => { hub.prefs = p; renderOptions(); }).catch(fail);
  async function setChatOption(key, value) {
    const previous = hub.prefs[key];
    hub.prefs = { ...hub.prefs, [key]: value }; renderOptions();
    try { await api("prefs", { method: "POST", body: { [key]: value } }); }
    catch (error) {
      if (hub.prefs[key] === value) { hub.prefs = { ...hub.prefs, [key]: previous }; renderOptions(); }
      fail(error);
    }
  }
  // -- which AI answers (your users: what the host allows them), and the helpers (the host) ---------------
  hub.aiModels = []; hub.helperChoices = [];
  async function loadAiOptions() {
    if (hub.isHost) {
      try {
        const groups = await fetch("/api/canvas/models", { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : []));
        hub.helperChoices = (Array.isArray(groups) ? groups : []).filter((g) => g.reachable).flatMap((g) =>
          (g.models || []).map((m) => ({ provider: g.provider, model: m.id, label: (m.label || m.id).startsWith(g.label || "") ? (m.label || m.id) : `${g.label || g.provider} · ${m.label || m.id}` })));
      } catch { hub.helperChoices = []; }
    } else {
      try { const data = await api("ai_models"); hub.aiModels = data.models || []; } catch { hub.aiModels = []; }
    }
    renderAiOptions();
  }
  const helperLabel = (h) => (hub.helperChoices.find((c) => c.provider === h.provider && c.model === h.model) || {}).label || h.model;
  function renderAiOptions() {
    const wrap = $("option-ai-wrap"), pick = $("option-ai");
    wrap.hidden = hub.isHost || !hub.aiModels.length;
    if (!wrap.hidden) {
      const chosen = hub.prefs.model ? JSON.stringify([hub.prefs.model.provider, hub.prefs.model.model]) : "";
      pick.replaceChildren(Object.assign(el("option", "", "The host's usual AI"), { value: "" }),
        ...hub.aiModels.map((m) => Object.assign(el("option", "", `${m.label}${m.left != null ? ` · ${m.left.toLocaleString()} credits left today` : ""}`), { value: JSON.stringify([m.provider, m.model]) })));
      pick.value = [...pick.options].some((o) => o.value === chosen) ? chosen : "";
    }
    const helpers = hub.prefs.helpers || [];
    $("option-helpers").hidden = !hub.isHost;
    $("option-helpers").textContent = helpers.length ? `Helpers: ${helpers.length}` : "Helpers: AI decides";
    $("helpers-picked").replaceChildren(...helpers.map((h, i) => { const chip = el("span", "file-chip", helperLabel(h) + (h.role ? ` · ${({ ui: "Look and design", code: "Code and backend", writing: "Writing", research: "Research" })[h.role] || h.role}` : "")); chip.append(button("×", "chip-x", () => setChatOption("helpers", helpers.filter((_, j) => j !== i)))); return chip; }));
    $("helpers-add-model").replaceChildren(...hub.helperChoices.map((c) => Object.assign(el("option", "", c.label), { value: JSON.stringify([c.provider, c.model]) })));
    renderRoles();
  }
  // Who does what: for each kind of work, a first and a second AI; pictures in order (ChatGPT, Gemini, this computer).
  const ROLES = [["images", "Pictures"], ["ui", "Look and design"], ["code", "Code and backend"], ["writing", "Writing"], ["research", "Research"]];
  function renderRoles() {
    const box = $("roles-box"); if (!box) return;
    const roles = hub.prefs.roles || {};
    const choices = hub.isHost ? hub.helperChoices : hub.aiModels;
    box.replaceChildren();
    for (const [role, label] of ROLES) {
      const row = el("div", "role-row"); row.append(el("span", "", label));
      for (const i of [0, 1]) {
        const pick = el("select"); pick.setAttribute("aria-label", `${label}, choice ${i + 1}`);
        pick.append(Object.assign(el("option", "", i ? "then nobody" : role === "images" ? "the usual" : "AI decides"), { value: "" }));
        if (role === "images") ["ChatGPT", "Gemini", "this computer"].forEach((m) => pick.append(Object.assign(el("option", "", (i ? "then " : "") + m), { value: m })));
        else choices.forEach((c) => pick.append(Object.assign(el("option", "", (i ? "then " : "") + c.label), { value: JSON.stringify([c.provider, c.model]) })));
        const now = (roles[role] || [])[i];
        pick.value = now ? (role === "images" ? now : JSON.stringify([now.provider, now.model])) : "";
        pick.onchange = () => {
          const list = [...(roles[role] || [])];
          if (pick.value) list[i] = role === "images" ? pick.value : (([provider, model]) => ({ provider, model }))(JSON.parse(pick.value)); else list.splice(i, 1);
          setChatOption("roles", { ...roles, [role]: list.filter(Boolean) });
        };
        if (i === 0 || (roles[role] || [])[0]) row.append(pick);
      }
      box.append(row);
    }
  }
  $("option-ai").onchange = () => { const v = $("option-ai").value; const [provider, model] = v ? JSON.parse(v) : []; setChatOption("model", v ? { provider, model } : null); };
  $("option-helpers").onclick = () => { const p = $("helpers-panel"); p.hidden = !p.hidden; $("option-helpers").setAttribute("aria-expanded", String(!p.hidden)); if (!p.hidden) loadAiOptions(); };
  $("helpers-add").onclick = () => { const v = $("helpers-add-model").value; if (!v) return; const [provider, model] = JSON.parse(v); const role = $("helpers-add-role").value; setChatOption("helpers", [...(hub.prefs.helpers || []), { provider, model, ...(role ? { role } : {}) }].slice(0, 6)); };
  $("helpers-clear").onclick = () => setChatOption("helpers", []);
  window.loadAiOptions = loadAiOptions; window.renderAiOptions = renderAiOptions;
  $("option-thinking").onchange = () => setChatOption("thinking", $("option-thinking").value);
  $("option-plan").onclick = () => setChatOption("plan", !hub.prefs.plan);
  $("option-attach").onclick = () => $("attach-input").click();
  async function upload(file) { const body = new FormData(); body.append("file", file); return api("assets", { method: "POST", body }); }
  $("attach-input").onchange = async (e) => {
    const files = [...e.target.files]; e.target.value = "";
    try { for (const file of files) hub.attached.push(await upload(file)); renderOptions(); } catch (error) { fail(error); }
  };
  window.chatOptions = () => {
    const options = { thinking: hub.prefs.thinking, plan: !!hub.prefs.plan,
      ...($("option-tool").value ? { tool: $("option-tool").value } : {}), ...(hub.attached.length ? { attachments: hub.attached.map((a) => a.id) } : {}),
      ...(window.talkOn && window.talkOn() ? { voice: true } : {}) };  // said in a call: the agent's voice AI answers
    return options;
  };
  window.chatAccepted = (message) => {
    const accepted = new Set(message.attachments || []);
    hub.attached = hub.attached.filter((a) => !accepted.has(a.id)); renderOptions();
    if (!$("review-card").hidden && $("review-text").value.trim() === message.text) $("review-card").hidden = true;
  };

  // -- what goes under a chat bubble ------------------------------------------------------------
  window.decorateBubble = (bubble, message) => {
    if (message.thinking) {
      const details = el("details", "thinking-note"); details.append(withIcon(el("summary", "", "Thinking"), "thought"), el("div", "", message.thinking));
      bubble.before(details);
    }
    if (message.action && message.action.kind === "ai_out") {  // the chat's AI ran out: carry on with another, or wait
      const row = el("div", "tool-actions"), act = message.action;
      for (const c of act.choices || []) row.append(button(`Carry on with ${c.label}`, "button", async () => {
        try { await api(`chats/${act.chat_id}`, { method: "POST", body: { ai: { provider: c.provider, model: c.model } } }); window.sendPrompt && window.sendPrompt(act.retry); row.replaceChildren(el("small", "", `${c.label} carries on.`)); } catch (e) { fail(e); }
      }));
      bubble.after(row);
    }
    for (const file of message.attachments || []) {
      const box = el("div", "attachment");
      if (file.inline && file.kind === "image") box.append(Object.assign(el("img"), { src: `${file.url}?inline=1`, alt: file.name, loading: "lazy", decoding: "async" }));
      if (file.inline && file.kind === "video") box.append(Object.assign(el("video"), { src: `${file.url}?inline=1`, controls: true, preload: "none" }));
      if (file.inline && file.kind === "audio") box.append(Object.assign(el("audio"), { src: `${file.url}?inline=1`, controls: true, preload: "none" }));
      box.append(Object.assign(el("a", "", `⬇ ${file.name}`), { href: file.url, download: file.name }));
      bubble.after(box);
    }
  };
  function showLiveThinking(text) {
    if (!hub.liveThinking) { hub.liveThinking = el("details", "thinking-note"); hub.liveThinking.open = true; hub.liveThinking.append(withIcon(el("summary", "", "Thinking"), "thought"), el("div")); $("messages").append(hub.liveThinking); }
    hub.liveThinking.lastChild.textContent += (hub.liveThinking.lastChild.textContent ? "\n\n" : "") + text;
    $("messages").scrollTop = $("messages").scrollHeight;
  }
  function clearLiveThinking() { if (hub.liveThinking) { hub.liveThinking.remove(); hub.liveThinking = null; } }

  // -- plans ------------------------------------------------------------------------------------
  // How far along a picture, video or voice is, on the phone, whichever tool or chat asked for it.
  function showMediaProgress(m) {
    let box = document.getElementById("media-progress");
    if (!box) {
      box = document.createElement("div");
      box.id = "media-progress";
      box.setAttribute("role", "status");
      box.style.cssText = "position:fixed;left:12px;right:12px;top:12px;z-index:9998;display:flex;flex-direction:column;gap:6px;pointer-events:none";
      document.body.append(box);
    }
    let card = document.getElementById(`mp-${m.id}`);
    if (!card) {
      card = document.createElement("div");
      card.id = `mp-${m.id}`;
      card.style.cssText = "background:#141b2e;color:#e6ebf5;border:1px solid #2a3550;border-radius:12px;padding:8px 10px;font:13px system-ui,sans-serif;box-shadow:0 6px 20px #0008";
      card.innerHTML = '<div style="display:flex;gap:8px"><b style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></b><span></span></div><div style="height:6px;border-radius:9px;background:#2a3550;margin-top:6px;overflow:hidden"><i style="display:block;height:100%;width:0;background:#6d5efc;transition:width .3s"></i></div><small style="display:block;color:#8d97b1;margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></small>';
      box.append(card);
    }
    withIcon(Object.assign(card.querySelector("b"), { textContent: m.label || "Making it" }), { image: "image", video: "film", voice: "speaker" }[m.kind] || "sparkles");
    card.querySelector("span").textContent = m.error ? "!" : `${m.percent}%`;
    card.querySelector("i").style.width = `${m.error ? 100 : m.percent}%`;
    card.querySelector("i").style.background = m.error ? "#f87171" : m.done ? "#34d399" : "#6d5efc";
    card.querySelector("small").textContent = m.error || (m.done ? "Done" : m.text);
    if (m.done) setTimeout(() => card.remove(), m.error ? 9000 : 4000);
  }

  // The laptop asking for your OK while you're on the phone: what it wants to do, its screen, and Allow / Don't allow.
  function showApproval(m) {
    if (document.getElementById(`approval-${m.id}`)) return;
    const card = document.createElement("div");
    card.id = `approval-${m.id}`;
    card.style.cssText = "position:fixed;left:12px;right:12px;bottom:12px;z-index:9999;background:#141b2e;color:#e6ebf5;border:1px solid " + (m.danger ? "#f87171" : "#6d5efc") + ";border-radius:14px;padding:12px;box-shadow:0 10px 30px #0008;font:14px system-ui,sans-serif";
    const title = document.createElement("div");
    title.style.cssText = "font-weight:600;margin-bottom:6px";
    title.textContent = m.args && m.args.email ? `${m.label}?` : `On your laptop: ${m.label || m.action}?`;
    card.append(title);
    if (m.args && Array.isArray(m.args.items)) {  // exactly what would be deleted
      const box = document.createElement("div");
      box.style.cssText = "background:#2a0b10;border-radius:8px;padding:8px;margin-bottom:8px;max-height:40vh;overflow:auto;white-space:pre-wrap;word-break:break-word;font-size:13px";
      box.textContent = `${m.args.items.length} ${m.args.kind || "items"} will be deleted for good:\n` + m.args.items.map((x) => `• ${x}`).join("\n");
      card.append(box);
    }
    if (m.args && m.args.email) {  // the email itself: Allow means exactly this
      const e = m.args.email;
      const box = document.createElement("div");
      box.style.cssText = "background:#0b1020;border-radius:8px;padding:8px;margin-bottom:8px;max-height:40vh;overflow:auto;white-space:pre-wrap;word-break:break-word;font-size:13px";
      const head = e.kind === "trash" ? [["Account", e.from], ["From", e.about], ["Subject", e.subject]]
        : [["From", e.from], ["To", e.to], ["Subject", e.subject]];
      box.textContent = head.map(([k, v]) => `${k}: ${v || ""}`).join("\n") + (e.body ? `\n\n${e.body}` : "");
      card.append(box);
    }
    if (m.screenshot && m.screenshot.data) {
      const img = document.createElement("img");
      img.src = `data:${m.screenshot.media_type || "image/jpeg"};base64,${m.screenshot.data}`;
      img.alt = "What the laptop's screen shows";
      img.style.cssText = "width:100%;max-height:30vh;object-fit:contain;border-radius:8px;margin-bottom:8px;background:#000";
      card.append(img);
    }
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:8px";
    for (const [label, yes] of [["Allow", true], ["Don't allow", false]]) {
      const b = document.createElement("button");
      b.textContent = label;
      b.style.cssText = `flex:1;padding:10px;border-radius:10px;border:0;font:inherit;font-weight:600;${yes ? "background:#6d5efc;color:#fff" : "background:#2a3550;color:#e6ebf5"}`;
      b.onclick = () => { window.canvasSend({ type: "approval_response", id: m.id, approved: yes }); card.remove(); };
      row.append(b);
    }
    card.append(row);
    document.body.append(card);
  }

  function showPlan(plan) {
    let card = document.querySelector(`[data-plan="${plan.id}"]`);
    if (card) return;
    card = el("article", "plan-card"); card.dataset.plan = plan.id;
    card.dataset.chat = plan.chat_id;
    card.hidden = plan.chat_id !== hub.chats.active;
    card.append(withIcon(el("strong", "", "Here's the plan. Change anything, then approve it."), "plan"));
    const list = el("ol");
    const addStep = (text) => { const li = el("li"); const input = Object.assign(el("input"), { value: text }); input.setAttribute("aria-label", "Plan step"); li.append(input, button("×", "icon-button danger", () => li.remove())); list.append(li); };
    plan.steps.forEach(addStep);
    const buttons = el("div", "action-buttons");
    const answer = (approved) => {
      const steps = [...list.querySelectorAll("input")].map((i) => i.value).filter((v) => v.trim());
      if (approved && !steps.length) return;
      window.canvasSend({ type: "plan_response", id: plan.id, approved, steps });
    };
    buttons.append(button("Approve and start", "allow", () => answer(true)),
      button("＋ Step", "", () => { if (list.children.length < 20) addStep(""); }),
      button("Cancel", "deny", () => answer(false)));
    card.append(list, buttons);
    $("plans").append(card);
  }

  function showQuestion(question) {
    if (document.querySelector(`[data-question="${question.id}"]`)) return;
    const card = el("form", "plan-card question-card");
    card.dataset.question = question.id;
    card.dataset.chat = question.chat_id;
    card.hidden = question.chat_id !== hub.chats.active;
    const title = el("strong", "", question.question);
    title.id = `question-${question.id}`;
    card.setAttribute("aria-labelledby", title.id);
    card.append(title);
    const answer = (response) => {
      if (!window.canvasSend({ type: "question_response", id: question.id, ...response })) toast("Reconnecting. Your answer is still here.");
    };
    if (question.options.length) {
      const choices = el("ol", "question-options");
      question.options.forEach(({ label, description }, index) => {
        const option = button(`${index + 1}. ${label}`, "question-choice", () => answer({ choice: index }));
        if (description) option.append(el("small", "", description));
        const item = el("li"); item.append(option); choices.append(item);
      });
      card.append(choices);
    }
    const input = el("input", "question-input");
    input.setAttribute("aria-label", "Your answer");
    input.placeholder = question.options.length ? "Or type your own answer" : "Type your answer";
    input.maxLength = 2000;
    const actions = el("div", "action-buttons");
    const useAnswer = el("button", "allow", "Use my answer");
    useAnswer.type = "submit";
    useAnswer.disabled = true;
    input.oninput = () => { useAnswer.disabled = !input.value.trim(); };
    card.onsubmit = (event) => { event.preventDefault(); if (input.value.trim()) answer({ text: input.value }); };
    actions.append(useAnswer, button("Cancel task", "deny", () => answer({ cancelled: true })));
    card.append(input, actions);
    $("plans").append(card);
  }

  // -- the approved steps stay fixed while their completion status updates -------------------------
  hub.taskPlans = {};
  function renderLivePlan() {
    const box = $("live-plan"), plan = hub.taskPlans[hub.chats.active];
    box.hidden = !plan;
    box.replaceChildren();
    if (!plan) return;
    const done = plan.steps.filter((s) => s.status === "done").length;
    const fill = el("i"); fill.style.width = `${(done * 100) / Math.max(1, plan.steps.length)}%`;
    const bar = el("div", "plan-bar"); bar.append(fill);
    const list = el("ol");
    plan.steps.forEach((step, i) => {
      const li = el("li", step.status);
      li.append(window.icon(step.status === "done" ? "done" : step.status === "doing" ? "doing" : "todo", `step-${step.status}`), el("span", "", `${i + 1}. ${step.text}`));
      list.append(li);
    });
    const actions = el("div", "tool-actions");
    if (!hub.agentBusy && plan.approved && done < plan.steps.length) {
      actions.append(button("Continue plan", "allow", () => window.canvasSend({ type: "chat", text: "continue", plan_button: plan.id })));
    }
    if (!hub.agentBusy) actions.append(withIcon(button("Delete plan", "deny", () => window.canvasSend({ type: "plan_edit", id: plan.id, op: "delete" })), "trash"));
    box.append(el("strong", "", `${plan.approved ? "Approved plan" : "Unapproved draft"} · ${done} of ${plan.steps.length} done`), bar, list, actions);
  }

  // -- tokens going up as they're written --------------------------------------------------------
  function showLiveTokens(m) {
    const line = $("live-tokens");
    if (!m.turn) { line.hidden = true; return; }
    line.hidden = false;
    line.replaceChildren(el("b", "", Number(m.turn).toLocaleString()), ` tokens so far${m.per_second ? ` · ${m.per_second} a second` : ""}`);
    if (window.tokensWritten) window.tokensWritten(m);
  }

  // -- scanning a code --------------------------------------------------------------------------
  let scanStream = null, scanTimer = null, scanEpoch = 0;
  function scanNote(text) { $("scan-note").hidden = !text; $("scan-note").textContent = text || ""; }
  function stopScan() {
    ++scanEpoch;
    clearInterval(scanTimer);
    scanStream?.getTracks().forEach(track => track.stop());
    scanStream = null;
    $("scan-video").srcObject = null;
    $("scan-live").hidden = true;
  }
  function readCode(source, width, height) {
    const canvas = Object.assign(document.createElement("canvas"), { width, height }), g = canvas.getContext("2d", { willReadFrequently: true });
    g.drawImage(source, 0, 0, width, height);
    const found = window.jsQR && window.jsQR(g.getImageData(0, 0, width, height).data, width, height);
    return found ? found.data : "";
  }
  function useCode(text) {
    if (typeof text !== "string" || text.length > 4096) return scanNote("That isn't one of Shared Canvas's codes.");
    let url; try { url = new URL(text); } catch { return scanNote("That isn't one of Shared Canvas's codes."); }
    const ours = /^https?:$/.test(url.protocol) && !url.username && !url.password &&
      ((url.pathname === "/mobile" && url.searchParams.get("signin")) || url.pathname === "/device/join");
    if (!ours) return scanNote("That isn't one of Shared Canvas's codes.");
    if (url.origin !== location.origin && !confirm(`Connect to ${url.origin}?`)) return;
    location.href = url.href;
  }
  window.scanQrImage = (image, width, height) => { const text = readCode(image, width, height); if (text) useCode(text); return text; };
  $("scan-import").onclick = () => { stopScan(); scanNote(""); $("scan-photo").click(); };
  $("scan-photo").onchange = async (e) => {
    const file = e.target.files[0]; e.target.value = "";
    if (!file) return;
    try {
      const bitmap = await createImageBitmap(file), scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
      try {
        if (!window.scanQrImage(bitmap, Math.max(1, Math.round(bitmap.width * scale)), Math.max(1, Math.round(bitmap.height * scale)))) scanNote("No QR code found in that image. Try again, closer and straight on.");
      } finally { bitmap.close(); }
    } catch { scanNote("Couldn't read that image."); }
  };
  let awaitingNativeQr = false, scannerHandoffTimer = null;
  function stopScannerHandoffNotice() {
    clearTimeout(scannerHandoffTimer);
    scannerHandoffTimer = null;
  }
  window.addEventListener("pagehide", stopScannerHandoffNotice);
  window.addEventListener("blur", stopScannerHandoffNotice);
  const nativeQr = /SharedCanvasNativeQr\/1(?:\s|$)/.test(navigator.userAgent);
  const androidBrowser = /Android/i.test(navigator.userAgent) && !nativeQr && !window.SharedCanvasPhone;
  const inBrowserCamera = () => window.isSecureContext && Boolean(navigator.mediaDevices?.getUserMedia);
  const scanButton = $("scan-open");
  if (androidBrowser && !inBrowserCamera()) {
    // This is an explicit Android app handoff, not a download and not browser-camera access.
    const inChrome = /\bChrome\//i.test(navigator.userAgent);
    const fallback = encodeURIComponent(location.origin + "/mobile#scan-card");
    scanButton.href = inChrome
      ? "intent://scan#Intent;scheme=sharedcanvas;package=dev.sharedcanvas.phone;S.browser_fallback_url=" + fallback + ";end"
      : "sharedcanvas://scan";
    scanButton.querySelector("span").textContent = "Open Android scanner";
    if (location.hash === "#scan-card") scanNote("Open the installed Shared Canvas app and use Scan QR at the top. If it isn't installed or updated yet, use Choose a QR image.");
  }
  function takeNativeQr(result) {
    if (!nativeQr || !result || (!awaitingNativeQr && result.source !== "native-toolbar")) return;
    if ($("app").hidden) return;
    awaitingNativeQr = false;
    delete window.__sharedCanvasNativeQrResult;
    if (result.value) useCode(result.value);
    else if (result.error) scanNote(String(result.error).slice(0, 300));
    else scanNote("");
  }
  document.addEventListener("sharedcanvas-native-qr-scan", event => takeNativeQr(event.detail));
  document.addEventListener("screen-change", () => takeNativeQr(window.__sharedCanvasNativeQrResult));
  takeNativeQr(window.__sharedCanvasNativeQrResult);
  scanButton.onclick = async (event) => {
    stopScan(); scanNote("");
    if (nativeQr) { awaitingNativeQr = true; return; }
    if (androidBrowser && !inBrowserCamera()) {
      stopScannerHandoffNotice();
      scannerHandoffTimer = setTimeout(() => {
        scannerHandoffTimer = null;
        if (!document.hidden && document.hasFocus()) {
          scanNote("Android didn’t open the scanner. Open Shared Canvas from Android’s app list and tap Scan QR at the top. If that button is missing, check the installed version in Android Settings → Apps → Shared Canvas.");
        }
      }, 1800);
      return;
    }
    event.preventDefault();
    if (!inBrowserCamera()) {
      scanNote("This browser page can't open the camera. Open the installed Android app, or use Choose a QR image.");
      return;
    }
    const epoch = scanEpoch;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
      if (scanEpoch !== epoch || document.hidden) { stream.getTracks().forEach(track => track.stop()); return; }
      scanStream = stream;
      const video = $("scan-video"); video.srcObject = stream;
      $("scan-live").hidden = false; await video.play();
      if (scanEpoch !== epoch) return;
      scanTimer = setInterval(() => { if (video.videoWidth) { const text = readCode(video, video.videoWidth, video.videoHeight); if (text) { stopScan(); useCode(text); } } }, 300);
    } catch { if (scanEpoch === epoch) { stopScan(); scanNote("Couldn't open the camera. Check camera permission, or choose a QR image."); } }
  };
  $("scan-stop").onclick = stopScan;
  document.addEventListener("screen-change", event => {
    if (event.detail?.name !== "home") { stopScan(); awaitingNativeQr = false; }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { stopScan(); stopScannerHandoffNotice(); }
  });

  // -- the codes to scan -------------------------------------------------------------------------
  async function loadPhoneLinks() {
    let data; try { data = await api("phone_links"); } catch { $("phone-card").hidden = true; return; }
    $("phone-links").replaceChildren(...data.links.map((l) => {
      const item = el("div", "qr-item"), code = el("div", "qr");
      code.innerHTML = l.svg; // made by this server from its own address
      code.setAttribute("role", "img"); code.setAttribute("aria-label", `Code to scan: ${l.label}`);
      const text = el("div");
      text.append(el("strong", "", l.label), el("p", "fine-print", l.about), Object.assign(el("a", "", l.url), { href: l.url }));
      item.append(code, text);
      return item;
    }));
  }

  // -- the tool collective ----------------------------------------------------------------------
  async function loadCollective() {
    try { const data = await api("collective"); const was = hub.isHost; hub.isHost = data.host; hub.items = data.items; $("add-mcp").hidden = !data.can_add_mcp; renderCollective(); renderOptions(); if (was !== hub.isHost || !hub.loadedAi) { hub.loadedAi = true; loadAiOptions(); } } catch (error) { /* offline: keep what's shown */ }
  }
  function renderCollective() {
    const root = $("collective");
    root.replaceChildren();
    for (const item of hub.items) {
      const card = el("article", "tool-card");
      const top = el("div", "tool-top");
      top.append(withIcon(el("span", "tool-icon"), window.toolIconName(item.icon)), el("strong", "", item.name), el("span", `tool-badge ${item.kind}`, `[${KIND[item.kind]}]`));
      card.append(top, el("small", "", item.owner ? `Added by a phone user · ${item.description}` : item.description));
      const actions = el("div", "tool-actions");
      if (item.opens && item.usable) actions.append(button(hub.tool && hub.tool.id === item.ref ? "Back to it" : "Open", "allow", () => { if (hub.tool && hub.tool.id === item.ref) setExpanded(true); else window.canvasSend({ type: "load_tool", tool_id: item.ref }); }));
      if (item.opens && !item.app) actions.append(Object.assign(el("a", "button", "⬇ Share"), { href: `/api/me/tools/${encodeURIComponent(item.ref)}/download`, download: `${item.name}.html`, title: "Download this tool, to send to someone else who has Shared Canvas" }));
      if (item.usable) actions.append(button("Use in chat", "", () => { $("option-tool").value = item.id; window.selectScreen("chat"); }));
      if (hub.isHost && !item.owner && (item.app || (!item.builtin && item.kind !== "html") || (item.kind === "html" && item.mine))) {
        const label = el("label", "share-toggle", " Users can use it");
        const box = Object.assign(el("input"), { type: "checkbox", checked: !!item.shared });
        box.onchange = () => { if (item.app && box.checked && !confirm(`Let users into ${item.name}? It would run on your laptop, and they could change things there through it. They can use it by hand; their AI still can't.`)) { box.checked = false; return; } api("share", { method: "POST", body: { kind: item.kind, ref: item.ref, shared: box.checked } }).then(loadCollective).catch(fail); };
        label.prepend(box); actions.append(label);
      }
      if ((item.mine || item.owner) && !item.builtin) {
        const path = item.kind === "api" ? `apis/${item.ref}` : item.kind === "mcp" ? `mcp/${encodeURIComponent(item.ref)}${item.owner ? `?owner=${item.owner}` : ""}` : `tools/${item.ref}`;
        actions.append(button("Remove", "deny", () => { if (confirm(`Remove ${item.name}?`)) api(path, { method: "DELETE" }).then(loadCollective).catch(fail); }));
      }
      card.append(actions); root.append(card);
    }
  }
  $("tool-upload").onchange = async (e) => {
    const file = e.target.files[0]; e.target.value = ""; if (!file) return;
    const body = new FormData(); body.append("file", file);
    try { await api("tools", { method: "POST", body }); await loadCollective(); toast("Tool added."); } catch (error) { fail(error); }
  };
  $("api-form").onsubmit = async (e) => {
    e.preventDefault();
    const key = $("api-key-name").value.trim();
    try {
      await api("apis", { method: "POST", body: { name: $("api-name").value, kind: $("api-kind").value, base_url: $("api-url").value, description: $("api-about").value,
        schema: $("api-schema").value, headers: key ? { [key]: $("api-key").value } : {} } });
      e.target.reset(); await loadCollective(); toast("API added.");
    } catch (error) { fail(error); }
  };
  $("mcp-form").onsubmit = async (e) => {
    e.preventDefault();
    const args = $("mcp-args").value.trim();
    try { await api("mcp", { method: "POST", body: { name: $("mcp-name").value, command: $("mcp-command").value, args } }); e.target.reset(); await loadCollective(); toast("MCP server added."); } catch (error) { fail(error); }
  };

  // -- the canvas: the same bridge as the desktop app ---------------------------------------------
  function frame() { return $("tool-frame"); }
  // A tool fills the screen above the bottom bar. Tapping Tools shrinks it away, to pick another; opening one brings it back.
  document.body.append($("canvas-card"));  // out of the page's layers, or it can't cover the whole screen
  function onTools() { return document.querySelector(".screen.active")?.dataset.screen === "tools"; }
  function setExpanded(on) {
    document.body.classList.toggle("tool-full", on);
    $("canvas-card").hidden = !on || !hub.tool || !onTools();
    document.documentElement.style.setProperty("--nav-height", `${document.querySelector(".bottom-nav")?.offsetHeight || 64}px`);
    toTool({ type: "action", name: "app_visible", args: { visible: on }, callId: "view" });
  }
  document.addEventListener("nav-again", (e) => { if (e.detail.name === "tools") setExpanded(false); });
  document.addEventListener("screen-change", (e) => {  // a live app needn't send pictures while another tab is showing
    const showing = e.detail.name === "tools" && document.body.classList.contains("tool-full") && !!hub.tool;
    $("canvas-card").hidden = !showing;
    toTool({ type: "action", name: "app_visible", args: { visible: showing }, callId: "view" });
  });
  async function showTool(tool) {
    hub.tool = tool; hub.version += 1;
    setExpanded(!!tool);
    if (!tool) return;
    $("canvas-title").textContent = tool.name; withIcon($("canvas-title"), window.toolIconName(tool.icon));
    const version = hub.version;
    try {
      const html = await fetch(`/api/me/tools/${encodeURIComponent(tool.id)}/html`, { credentials: "same-origin" }).then((r) => { if (!r.ok) throw new Error(`Couldn't open ${tool.name}`); return r.text(); });
      if (version !== hub.version) return;
      const old = frame();
      const next = Object.assign(el("iframe"), { id: "tool-frame", title: tool.name, srcdoc: html });
      next.dataset.toolId = tool.id;
      next.setAttribute("sandbox", "allow-scripts allow-modals allow-forms allow-downloads");
      old.replaceWith(next);
    } catch (error) { fail(error); }
    renderCollective();
  }
  function toTool(message) { const f = frame(); if (f && f.contentWindow) f.contentWindow.postMessage({ __cw: 1, ...message }, "*"); }
  async function exportFromTool(blob, name) {
    if (!/SharedCanvasAndroid\//.test(navigator.userAgent) || !(blob instanceof Blob) || !blob.size) return;
    if (blob.size > 64 * 1024 * 1024) { toast("This export is over 64 MB. Save it from the laptop."); return; }
    if (hub.exporting) { toast("One export is already being saved."); return; }
    hub.exporting = true;
    try {
      const file = await upload(new File([blob], String(name || "export").slice(0, 120), { type: blob.type }));
      const link = Object.assign(el("a"), { href: file.url, download: file.name });
      document.body.append(link); link.click(); link.remove();
    } catch (error) { fail(error); }
    finally { hub.exporting = false; }
  }
  let codeExportBusy = false;
  async function exportCodeFromPhone(frameWindow, data) {
    const report = (args) => frameWindow.postMessage({ __cw: 1, type: "action", name: "code_export_status", args }, "*");
    if (!data || !["zip", "exe", "apk"].includes(data.target)) return;
    if (codeExportBusy) return report({ error: "An export is already running." });
    codeExportBusy = true;
    try {
      const response = await fetch("/api/canvas/code/export", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      if (!response.ok) {
        const problem = await response.json().catch(() => null);
        throw new Error(typeof problem?.detail === "string" ? problem.detail : "Couldn't build the file.");
      }
      const disposition = response.headers.get("Content-Disposition") || "";
      if (!disposition.startsWith("attachment;")) throw new Error("Sign in to Shared Canvas and try again.");
      const name = disposition.match(/filename="([A-Za-z0-9 _.-]+)"/)?.[1] || ("Shared Canvas App." + data.target);
      const blob = await response.blob();
      if (frame()?.contentWindow !== frameWindow) return;
      if (/SharedCanvasAndroid\//.test(navigator.userAgent)) {
        // Android WebView cannot download Blob URLs. Save in the signed-in user's Files, then download over HTTP.
        const file = await upload(new File([blob], name, { type: blob.type }));
        const link = Object.assign(el("a"), { href: file.url, download: file.name });
        document.body.append(link); link.click(); link.remove();
        report({ notice: "Saved to Files. Download requested." });
      } else {
        const url = URL.createObjectURL(blob);
        const link = Object.assign(el("a"), { href: url, download: name });
        document.body.append(link); link.click(); link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
        report({ notice: "Download requested." });
      }
    } catch (error) { report({ error: error.message || "Export failed." }); }
    finally { codeExportBusy = false; }
  }
  function previewNotebookFile(asset) {
    if (!asset || typeof asset.id !== "string" || !/^[a-f0-9]{12}$/.test(asset.id)) return;
    const dialog = el("dialog", "notebook-file-dialog");
    const title = String(asset.name || "Notebook output").slice(0, 120);
    dialog.setAttribute("aria-label", title);
    const url = `/api/me/assets/${asset.id}/file`;
    dialog.append(el("h2", "", title));
    if (asset.kind === "image") dialog.append(Object.assign(el("img"), { src: `${url}?inline=1`, alt: title }));
    else if (asset.kind === "video" || asset.kind === "audio") {
      dialog.append(Object.assign(el(asset.kind), { src: `${url}?inline=1`, controls: true, preload: "metadata" }));
    }
    dialog.append(Object.assign(el("a", "button", "Download"), { href: url, download: title }),
      button("Close", "button", () => dialog.close()));
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    document.body.append(dialog); dialog.showModal();
  }
  // A Mermaid diagram (Notebook's mind maps and timelines), as on the laptop: drawn in "strict" mode and shown as an
  // <img> of the SVG, so nothing in its text can run. The drawing code (2.5 MB) loads the first time one is shown.
  let mermaidLoading = null, diagramCount = 0;
  function loadMermaid() {
    mermaidLoading ||= new Promise((resolve, reject) => {
      const s = Object.assign(document.createElement("script"), { src: "/static/vendor/mermaid-11.4.1.min.js?v=1" });
      s.onload = () => {
        window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", htmlLabels: false, flowchart: { htmlLabels: false },
          theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "default", fontFamily: "system-ui, sans-serif" });
        resolve(window.mermaid);
      };
      s.onerror = () => { mermaidLoading = null; reject(new Error("Couldn't load the diagram drawer")); };
      document.head.append(s);
    });
    return mermaidLoading;
  }
  function showDiagram(text) {
    const dialog = el("dialog", "notebook-file-dialog diagram-dialog");
    dialog.setAttribute("aria-label", "Diagram");
    const body = el("div", "diagram-body", "Drawing…");
    dialog.append(body, button("Close", "button", () => dialog.close()));
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    document.body.append(dialog); dialog.showModal();
    loadMermaid().then((m) => m.render(`phone-diagram-${++diagramCount}`, text)).then(({ svg }) => {
      const img = Object.assign(el("img"), { alt: "Diagram", src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}` });
      body.replaceChildren(img);
    }).catch((error) => {
      body.replaceChildren(el("p", "", `Couldn't draw this diagram: ${String(error?.message || error).split("\n")[0]}`), Object.assign(el("pre"), { textContent: text }));
    });
  }
  window.addEventListener("message", (e) => {
    const f = frame(), m = e.data;
    if (!f || e.source !== f.contentWindow || !hub.tool || f.dataset.toolId !== hub.tool.id || !m || m.__cw !== 1 || typeof m !== "object") return;
    if (m.type === "event" && f.dataset.toolId === "sample-code" && m.name === "code_export") exportCodeFromPhone(e.source, m.data?.input);
    else if (m.type === "download") exportFromTool(m.blob, m.name);
    else if (m.type === "ready") window.canvasSend({ type: "tool_ready", tool_id: hub.tool.id, manifest: m.manifest, state: m.state });
    else if (m.type === "patch" && m.patch && typeof m.patch === "object") window.canvasSend({
      type: m.source === "action" ? "action_patch" : "human_patch",
      tool_id: f.dataset.toolId, patch: m.patch, expected: m.expected, call_id: m.callId,
    });
    else if (m.type === "focus") window.canvasSend({ type: "focus", id: String(m.id), active: !!m.active });
    else if (m.type === "action_result") window.canvasSend({ type: "action_result", call_id: m.callId, ok: !!m.ok, result: m.result == null ? null : m.result, error: m.error });
    else if (m.type === "event" && m.name === "show_diagram" && typeof m.data?.text === "string") showDiagram(m.data.text.slice(0, 20000));  // any tool: it's only drawn as a picture
    else if (m.type === "event" && ((f.dataset.toolId === "sample-notebook" && m.name === "notebook_preview") || (f.dataset.toolId === "sample-media_studio" && m.name === "media_preview"))) previewNotebookFile(m.data?.input);
    else if (m.type === "event" && m.data && (m.data.text || m.data.html || m.data.op)) window.canvasSend({ type: "tool_event", text: m.data.text, name: m.name, html: m.data.html, title: m.data.title, op: m.data.op, url: m.data.url, id: m.data.id, source: m.data.source, input: m.data.input });
  });

  // -- files ------------------------------------------------------------------------------------
  const size = (n) => (n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
  async function loadFiles() { try { renderFiles(await api("assets")); } catch (error) { /* offline */ } }
  function renderFiles(files) {
    const root = $("files-list");
    root.replaceChildren();
    if (!files.length) root.append(el("div", "empty-state", "Nothing here yet. Upload something, or ask the AI to make or edit a file."));
    for (const file of files) {
      const card = el("article", "tool-card");
      if (file.inline && file.kind === "image") card.append(Object.assign(el("img", "file-preview"), { src: `${file.url}?inline=1`, alt: file.name, loading: "lazy" }));
      if (file.inline && file.kind === "video") card.append(Object.assign(el("video", "file-preview"), { src: `${file.url}?inline=1`, controls: true, preload: "none" }));
      if (file.inline && file.kind === "audio") card.append(Object.assign(el("audio", "file-preview"), { src: `${file.url}?inline=1`, controls: true, preload: "none" }));
      card.append(el("strong", "", file.name), el("small", "", `${file.kind} · ${size(file.size)}`));
      const actions = el("div", "tool-actions");
      actions.append(Object.assign(el("a", "button", "⬇ Download"), { href: file.url, download: file.name }),
        button("Edit with AI", "", () => { if (!hub.attached.some((a) => a.id === file.id)) hub.attached.push(file); renderOptions(); $("prompt").placeholder = `What should change in ${file.name}?`; window.selectScreen("chat"); }),
        button("Delete", "deny", () => { if (confirm(`Delete ${file.name}?`)) api(`assets/${file.id}`, { method: "DELETE" }).catch(fail); }));
      card.append(actions); root.append(card);
    }
  }
  $("file-upload").onchange = async (e) => {
    const files = [...e.target.files]; e.target.value = "";
    try { for (const file of files) await upload(file); toast("Uploaded."); await loadFiles(); } catch (error) { fail(error); }
  };

  // -- background -------------------------------------------------------------------------------
  function applyBackground(bg) {
    bg = bg || { type: "default" };
    const layer = $("bg-layer"), body = document.body;
    body.classList.toggle("light", bg.type === "white");
    layer.style.cssText = ""; layer.hidden = true; body.style.background = "";
    if (bg.type === "black") body.style.background = "#000";
    else if (bg.type === "white") body.style.background = "#fff";
    else if (bg.type === "gradient") {
      const stops = bg.stops.map((s) => `${s.color} ${s.at}%`).join(", ");
      body.style.background = bg.shape === "radial" ? `radial-gradient(circle at center, ${stops})` : bg.shape === "conic" ? `conic-gradient(from ${bg.angle}deg at center, ${stops})` : `linear-gradient(${bg.angle}deg, ${stops})`;
      body.style.backgroundAttachment = "fixed";
    } else if (bg.type === "image") {
      body.style.background = "#000"; layer.hidden = false;
      layer.style.backgroundImage = `url(/api/me/assets/${bg.asset}/file?inline=1)`;
      layer.style.opacity = bg.opacity / 100; layer.style.filter = `blur(${bg.blur}px)`;
    }
  }
  function renderBackgroundForm() {
    const bg = hub.prefs.background || { type: "default" };
    $("bg-type").value = bg.type;
    $("bg-gradient").hidden = bg.type !== "gradient";
    $("bg-image").hidden = bg.type !== "image";
    if (bg.type === "gradient") {
      $("bg-shape").value = bg.shape; $("bg-angle").value = bg.angle;
      const root = $("bg-stops"); root.replaceChildren();
      bg.stops.forEach((stop, i) => {
        const row = el("div", "bg-stop");
        const color = Object.assign(el("input"), { type: "color", value: stop.color });
        const at = Object.assign(el("input"), { type: "range", min: 0, max: 100, value: stop.at });
        color.setAttribute("aria-label", `Color ${i + 1}`); at.setAttribute("aria-label", `Position of color ${i + 1}`);
        const update = () => { bg.stops[i] = { color: color.value, at: Number(at.value) }; saveBackground(bg); };
        color.onchange = update; at.onchange = update;
        row.append(color, at);
        if (bg.stops.length > 2) row.append(button("×", "icon-button danger", () => { bg.stops.splice(i, 1); saveBackground(bg); }));
        root.append(row);
      });
    }
    if (bg.type === "image") { $("bg-opacity").value = bg.opacity; $("bg-blur").value = bg.blur; }
  }
  function saveBackground(bg) { setPrefs({ background: bg }).then(() => { applyBackground(hub.prefs.background); renderBackgroundForm(); }); }
  $("bg-type").onchange = () => {
    const type = $("bg-type").value;
    if (type === "image") { $("bg-file").click(); return; }
    saveBackground(type === "gradient" ? { type, shape: "linear", angle: 135, stops: [{ color: "#1e1b4b", at: 0 }, { color: "#0f766e", at: 100 }] } : { type });
  };
  $("bg-file").onchange = async (e) => {
    const file = e.target.files[0]; e.target.value = "";
    if (!file) { renderBackgroundForm(); return; }
    try { const asset = await upload(file); saveBackground({ type: "image", asset: asset.id, opacity: 100, blur: 0 }); } catch (error) { fail(error); renderBackgroundForm(); }
  };
  const gradientChange = () => saveBackground({ ...hub.prefs.background, shape: $("bg-shape").value, angle: Number($("bg-angle").value) });
  $("bg-shape").onchange = gradientChange; $("bg-angle").onchange = gradientChange;
  $("bg-add-stop").onclick = () => { const bg = hub.prefs.background; if (bg.stops.length < 8) saveBackground({ ...bg, stops: [...bg.stops, { color: "#f59e0b", at: 50 }] }); };
  const imageChange = () => saveBackground({ ...hub.prefs.background, opacity: Number($("bg-opacity").value), blur: Number($("bg-blur").value) });
  $("bg-opacity").onchange = imageChange; $("bg-blur").onchange = imageChange;

  // -- replies as they're written ---------------------------------------------------------------
  let liveBubble = null, liveNode = null, pendingWords = "", paintQueued = false;
  function streamReply(m) {
    if (m.reset) { endStream(); return; }
    if (!liveBubble) { liveBubble = window.addBubble("assistant", ""); liveNode = document.createTextNode(""); liveBubble.append(liveNode); }
    pendingWords += m.text;
    if (!paintQueued) { paintQueued = true; setTimeout(paintWords, 66); }
  }
  function paintWords() {  // however fast words arrive, the screen updates about 15 times a second
    paintQueued = false;
    if (!liveNode) return;
    liveNode.appendData(pendingWords); pendingWords = "";
    const list = $("messages"); list.scrollTop = list.scrollHeight;
  }
  function endStream() { if (liveBubble) liveBubble.remove(); liveBubble = null; liveNode = null; pendingWords = ""; }

  // -- profile picture --------------------------------------------------------------------------
  function showAvatar() {
    const version = hub.prefs && hub.prefs.avatar;
    window.myAvatar = version ? `/api/me/avatar?v=${version}` : "";
    const preview = $("avatar-preview");
    preview.hidden = !version; $("avatar-remove").hidden = !version;
    if (version) preview.src = window.myAvatar;
  }
  $("avatar-file").onchange = async (e) => {
    const file = e.target.files[0]; e.target.value = "";
    if (!file) return;
    const body = new FormData(); body.append("file", file);
    try { hub.prefs = await api("avatar", { method: "POST", body }); showAvatar(); toast("Profile picture saved."); } catch (error) { fail(error); }
  };
  $("avatar-remove").onclick = async () => { try { hub.prefs = await api("avatar", { method: "DELETE" }); showAvatar(); } catch (error) { fail(error); } };

  // -- talk mode: speak, hear the reply, keep going ---------------------------------------------
  let talking = false, quietRounds = 0;
  window.talkOn = () => talking;
  const liveMic = () => !window.canvasNativeTalk && !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  function setTalking(on) {
    talking = on; quietRounds = 0;
    $("talk").setAttribute("aria-pressed", String(on));
    $("talk").classList.toggle("active", on);
    if (on) { $("speak").checked = true; window.voice(); }
    else {
      if ("speechSynthesis" in window) speechSynthesis.cancel();
      if (window.stopVoice) window.stopVoice();  // stop listening right away, not after the next pause
      $("voice-status").textContent = "";
    }
  }
  document.addEventListener("end-call", () => { setTalking(false); toast("Call ended."); });
  function listenAgain() {
    if (!talking) return;
    if (liveMic()) window.voice();
    else if (!window.canvasNativeTalk) $("voice-status").textContent = "Tap Voice to answer";  // a phone's recorder must be opened by a tap
  }
  $("talk").onclick = () => setTalking(!talking);
  document.addEventListener("reply-spoken", listenAgain);
  document.addEventListener("nothing-heard", () => { if (++quietRounds >= 8) setTalking(false); else listenAgain(); });

  // -- bug reports ------------------------------------------------------------------------------
  const BUG_LABELS = { new: "New", fixing: "AI is working on it", fixed: "Fixed", wontfix: "Won't fix" };
  function bugNote(text) { $("bug-note").textContent = text || ""; $("bug-note").hidden = !text; }
  async function loadBugs() {
    let data; try { data = await api("bugs"); } catch { return; }
    $("bug-label").textContent = data.host && data.open ? `Bugs (${data.open})` : data.host ? "Bugs" : "Report a bug";
    const root = $("bug-list"); root.replaceChildren();
    for (const bug of data.bugs) {
      const card = el("article", "tool-card");
      card.append(el("small", "", `${BUG_LABELS[bug.status] || bug.status} · ${data.host ? (bug.reporter || "You") + " · " : ""}${new Date(bug.ts * 1000).toLocaleString()}`), el("p", "", bug.text));
      if (data.host) {
        const row = el("div", "tool-actions");
        if (bug.status !== "fixed") {
          row.append(button("Fix with AI", "primary", async () => {
            try { const out = await api(`bugs/${bug.id}/fix`, { method: "POST" }); if (out.started) { toast("The AI is working on it. Watch the chat."); $("bug-panel").hidden = true; } else bugNote(out.needs); } catch (error) { fail(error); }
          }), button("Mark fixed", "", () => api(`bugs/${bug.id}`, { method: "POST", body: { status: "fixed" } }).then(loadBugs).catch(fail)));
        }
        row.append(button("Delete", "deny", () => api(`bugs/${bug.id}`, { method: "DELETE" }).then(loadBugs).catch(fail)));
        card.append(row);
      }
      root.append(card);
    }
  }
  $("bug-open").onclick = () => { const panel = $("bug-panel"); panel.hidden = !panel.hidden; if (!panel.hidden) { bugNote(""); loadBugs(); panel.scrollIntoView({ block: "nearest" }); } };
  $("bug-form").onsubmit = async (e) => {
    e.preventDefault(); bugNote("");
    try {
      await api("bugs", { method: "POST", body: { text: $("bug-text").value, where: hub.tool ? `phone, tool: ${hub.tool.name}` : "phone, chat", errors: bugErrors } });
      e.target.reset(); bugNote("Thanks, it's reported."); loadBugs();
    } catch (error) { bugNote(error.message); }
  };
  const bugErrors = [];
  window.addEventListener("error", (e) => { bugErrors.push(String(e.message)); bugErrors.splice(0, bugErrors.length - 5); });

  // -- temperatures -----------------------------------------------------------------------------
  function showPrefs() {
    if ($("work-compress")) $("work-compress").checked = !hub.prefs || hub.prefs.compress !== false;
    window.tempUnit = (hub.prefs && hub.prefs.temp_unit) || "C";
    $("temp-unit").value = window.tempUnit;
    const accent = hub.prefs && hub.prefs.accent;
    if (accent) { document.documentElement.style.setProperty("--mint", accent); $("accent-color").value = accent; }
    else document.documentElement.style.removeProperty("--mint");
  }
  $("temp-unit").onchange = (e) => api("prefs", { method: "POST", body: { temp_unit: e.target.value } }).catch(fail);

  // -- check a message before it goes -----------------------------------------------------------
  let reviewOn = false;
  try { reviewOn = localStorage.getItem("reviewFirst") === "1"; } catch { /* private window */ }
  window.reviewFirst = () => reviewOn;
  function showReviewOption() {
    $("option-review").setAttribute("aria-pressed", String(reviewOn));
    $("option-review").classList.toggle("active", reviewOn);
    $("send-now").hidden = !reviewOn;
  }
  $("option-review").onclick = () => {
    reviewOn = !reviewOn;
    try { localStorage.setItem("reviewFirst", reviewOn ? "1" : "0"); } catch { /* private window */ }
    showReviewOption();
  };
  window.showReview = (text) => { $("review-text").value = text; $("review-card").hidden = false; $("review-text").focus(); };
  $("review-send").onclick = () => { const text = $("review-text").value.trim(); if (text) window.sendPrompt(text, true); };
  $("review-back").onclick = () => { $("prompt").value = $("review-text").value; $("review-card").hidden = true; $("prompt").dispatchEvent(new Event("input")); };
  $("send-now").onclick = () => { const text = $("prompt").value.trim(); if (text) window.sendPrompt(text, true); };
  showReviewOption();

  // -- slash commands ---------------------------------------------------------------------------
  let commands = [];
  async function loadCommands() {
    try { commands = await api("commands"); } catch { return; }
    const root = $("commands-list"), parts = [];
    let group = null;
    for (const c of commands) {
      if ((c.group || "Your commands") !== group) { group = c.group || "Your commands"; parts.push(el("h3", "", group)); }
      const row = el("div");
      row.append(el("code", "", `/${c.name}${c.hint ? ` ${c.hint}` : ""}`), el("span", "", c.about));
      if (c.custom) row.append(button("Delete", "text-button", () => api(`commands/${c.name}`, { method: "DELETE" }).then(loadCommands).catch(fail)));
      parts.push(row);
    }
    root.replaceChildren(...parts);
  }
  $("command-form").onsubmit = (e) => {
    e.preventDefault();
    api("commands", { method: "POST", body: { name: $("command-name").value, prompt: $("command-prompt").value } })
      .then(() => { $("command-name").value = ""; $("command-prompt").value = ""; toast("Saved. Type / in the chat to use it."); loadCommands(); }).catch(fail);
  };
  $("command-ai").onclick = () => {
    const name = $("command-name").value.trim(), what = $("command-prompt").value.trim();
    if (!name || !what) return toast("Give it a name and say what you want it to do.");
    window.canvasSend({ type: "chat", text: `/command ai ${name} ${what}` });
    $("command-name").value = ""; $("command-prompt").value = "";
    toast("Asked the AI. See the chat.");
  };
  function showWorkPrefs() {
    if (document.activeElement !== $("work-steps")) $("work-steps").value = hub.prefs.steps || "";
    $("work-plan").value = hub.prefs.plan ? "on" : "off";
  }
  $("work-compress").onchange = (e) => api("prefs", { method: "POST", body: { compress: e.target.checked } }).then((p) => { hub.prefs = p; }).catch(fail);
  $("work-steps").onchange = (e) => api("prefs", { method: "POST", body: { steps: Number(e.target.value) || 0 } }).then((p) => { hub.prefs = p; toast("Saved."); }).catch(fail);
  $("work-plan").onchange = (e) => api("prefs", { method: "POST", body: { plan: e.target.value === "on" } }).then((p) => { hub.prefs = p; }).catch(fail);
  $("prompt").addEventListener("input", () => {
    const text = $("prompt").value, menu = $("slash-menu");
    const word = text.startsWith("/") && !/\s/.test(text) ? text.slice(1).toLowerCase() : null;
    const hits = word === null ? [] : commands.filter((c) => c.name.startsWith(word));
    menu.hidden = !hits.length;
    menu.replaceChildren(...hits.map((c) => {
      const item = button("", "slash-item", () => { $("prompt").value = `/${c.name} `; menu.hidden = true; $("prompt").focus(); $("prompt").dispatchEvent(new Event("input")); });
      item.append(el("b", "", `/${c.name}`), el("span", "", c.about));
      return item;
    }));
  });

  // -- links the AI offers ----------------------------------------------------------------------
  function showLink(m) {
    if (!/^https:\/\//.test(m.url)) return;
    const link = Object.assign(el("a", "button primary full", `↗ ${m.label}`), { href: m.url, target: "_blank", rel: "noopener noreferrer" });
    link.onclick = () => setTimeout(() => link.remove(), 300);
    $("links").append(link);
    link.scrollIntoView({ block: "nearest" });
  }

  // -- connected computers ----------------------------------------------------------------------
  const gb = (mb) => `${(mb / 1024).toFixed(1)} GB`;
  async function deviceCall(path, options = {}) {
    const r = await fetch(path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...options });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || "That didn't work");
    return data;
  }
  function meter(label, value, detail) {
    const row = el("div", "device-meter");
    const bar = el("i"); bar.style.width = `${Math.max(0, Math.min(100, value || 0))}%`;
    const track = el("span", "device-bar"); track.append(bar);
    row.append(el("small", "", label), track, el("small", "", detail));
    return row;
  }
  // Yours to lend, while you want to. It stops by itself when the time's up or you close the app.
  function lendControls(d) {
    const box = el("div", "lend-controls");
    box.append(el("small", "", d.share_until ? `Lending until ${new Date(d.share_until * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : "Add this device to the shared pool"));
    const send = (share, minutes) => deviceCall(`/api/devices/${d.id}`, { method: "POST", body: JSON.stringify({ share, minutes }) }).then(loadDevices).catch(fail);
    const time = Object.assign(el("select"), { ariaLabel: "For how long" });
    for (const [value, text] of [[0, "Until I close the app"], [30, "For 30 minutes"], [60, "For 1 hour"], [240, "For 4 hours"], [1440, "For a day"]]) time.append(Object.assign(el("option", "", text), { value }));
    const left = d.share_until ? Math.ceil((d.share_until - Date.now() / 1000) / 60) : 0;
    for (const [key, label] of [["ram", "RAM"], ["vram", "VRAM"], ["storage", "Storage"]]) {
      const line = el("label", "share-toggle", ` ${label}`);
      const toggle = Object.assign(el("input"), { type: "checkbox", checked: !!(d.share && d.share[key]) });
      toggle.onchange = () => send({ ...(d.share || {}), [key]: toggle.checked }, Number(time.value) || left);
      line.prepend(toggle); box.append(line);
    }
    box.append(time);
    return box;
  }
  async function browseFiles(d, trail) {
    const box = $("device-files"); box.hidden = false; box.replaceChildren(el("strong", "", `${d.name}: looking…`));
    box.scrollIntoView({ block: "nearest" });
    const path = trail[trail.length - 1];
    let found;
    try { found = await deviceCall(`/api/devices/${d.id}/files?path=${encodeURIComponent(path)}`); }
    catch (error) { box.replaceChildren(el("strong", "", d.name), el("small", "", error.message), button("Close", "", () => { box.hidden = true; })); return; }
    const top = el("div", "tool-actions");
    if (trail.length > 1) top.append(button("Back", "", () => browseFiles(d, trail.slice(0, -1))));
    top.append(button("Close", "", () => { box.hidden = true; }));
    box.replaceChildren(el("strong", "", d.name), top);
    if (!found.items.length) box.append(el("small", "", "Nothing here."));
    for (const f of found.items) {
      if (f.folder) box.append(withIcon(button(f.name, "file-row", () => browseFiles(d, [...trail, f.path])), "folder"));
      else box.append(withIcon(Object.assign(el("a", "file-row", `${f.name} · ${f.size >= 1048576 ? `${(f.size / 1048576).toFixed(1)} MB` : `${Math.ceil(f.size / 1024)} KB`}`), { href: `/api/devices/${d.id}/file?path=${encodeURIComponent(f.path)}`, download: f.name }), "file"));
    }
  }
  function showPoolOnOverview(data) {
    const line = $("pool-line"); line.hidden = false;
    $("studio-card").hidden = !data.host;
    const ram = (data.pools || {}).ram || {};
    line.replaceChildren(el("strong", "", `All devices: ${ram.total_mb ? `${gb(ram.used_mb)} of ${gb(ram.total_mb)} RAM` : "memory unknown"}`));
    for (const d of data.devices.filter((x) => x.online)) {
      const s = d.stats || {};
      line.append(withIcon(el("small", "", `${d.name}: RAM ${s.ram && s.ram.usage != null ? Math.round(s.ram.usage) : "–"}%, CPU ${s.cpu && s.cpu.usage != null ? Math.round(s.cpu.usage) : "–"}%`), d.laptop ? "laptop" : d.info && d.info.os === "Android" ? "phone" : "laptop"));
    }
    line.style.display = "grid"; line.style.gap = "4px";
    showTraining(data);
  }
  // Models being trained (or practising) on the laptop, like the Training section of the laptop's gauges. Host only.
  function showTraining(data) {
    const card = $("training-card");
    const laptop = (data.devices || []).find((d) => d.laptop && d.online);
    const runs = data.host && laptop ? ((laptop.stats || {}).training || []) : [];
    card.hidden = !runs.length;
    if (!runs.length) return;
    const clock = (s) => { const m = Math.round(s / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`; };
    const row = (k, v) => { const r = el("div", "training-row"); r.append(el("small", "", k), el("strong", "", String(v))); return r; };
    card.replaceChildren(el("span", "eyebrow", "ON YOUR LAPTOP"), el("h2", "", "Training"));
    for (const r of runs) {
      const pct = r.pct != null ? r.pct : r.total ? Math.min(100, 100 * (r.step || 0) / r.total) : 0;
      const left = r.eta ? Math.max(0, r.eta - Date.now() / 1000) : null;
      card.append(el("strong", "", r.name),
        meter(`${Math.floor(pct)}%`, pct, left != null ? `${clock(left)} left, done about ${new Date(Date.now() + left * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : ""));
      if (r.kind) card.append(row("Kind", r.kind));
      if (r.total) card.append(row("Step", `${(r.step || 0).toLocaleString()} of ${r.total.toLocaleString()}`));
      if (r.loss != null) card.append(row("Loss (lower is better)", r.loss));
      if (r.val_loss != null) card.append(row("Validation loss (lower is better)", r.val_loss));
      if (r.tries != null) card.append(row("Tasks it finished", `${r.wins || 0} of ${r.tries}`));
      if (r.examples != null) card.append(row("Examples saved for training", r.examples.toLocaleString()));
      if (r.learning) card.append(el("small", "", `Learning now: ${r.learning}`));
    }
    card.querySelectorAll(".training-row").forEach((r) => Object.assign(r.style, { display: "flex", justifyContent: "space-between", gap: "8px" }));
    card.style.display = "grid"; card.style.gap = "4px";
  }
  async function loadDevices() {
    if (document.hidden) return;
    const onHome = !!$("ram-value").offsetParent;
    if (!$("devices-card").offsetParent && !onHome) return;
    let data; try { data = await deviceCall("/api/devices"); } catch { return; }
    if (!$("devices-card").offsetParent) { showPoolOnOverview(data); return; }
    showPoolOnOverview(data);
    const pools = $("device-pools"); pools.replaceChildren();
    for (const [key, label] of [["ram", "RAM"], ["vram", "VRAM"], ["storage", "Storage"]]) {
      const p = (data.pools || {})[key] || {};
      const box = el("div", "pool-card");
      box.append(el("small", "", label), el("strong", "", p.total_mb ? gb(p.total_mb) : "None"), meter("", p.total_mb ? 100 * p.used_mb / p.total_mb : 0, `${p.devices || 0} device${p.devices === 1 ? "" : "s"}`));
      pools.append(box);
    }
    const root = $("devices-list");
    if (root.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") return;  // don't redraw under someone's fingers
    root.replaceChildren();
    for (const d of data.devices) {
      const card = el("article", "tool-card");
      card.append(el("strong", "", d.name), el("small", "", `${d.owner}${d.online ? " · connected" : " · offline"}${d.runner && d.runner.model ? ` · running ${d.runner.model}` : ""}`));
      const s = d.stats || {};
      const hardware = s.hardware || {};
      const form = { desktop: "Desktop PC", laptop: "Laptop", tablet: "Tablet" }[d.form_factor || hardware.form_factor];
      const cpu = hardware.cpu_model;
      const gpuNames = Array.isArray(hardware.gpu_names) ? hardware.gpu_names : [];
      if (form || hardware.os) card.append(el("small", "", [form, hardware.os].filter(Boolean).join(" · ")));
      if (cpu) card.append(el("small", "", cpu + (hardware.cpu_cores ? " · " + hardware.cpu_cores + " cores" : "")));
      if (gpuNames.length && !(s.gpus || []).some((g) => g.name)) card.append(el("small", "", gpuNames.join(" · ")));
      if (d.online && s.ram && s.ram.total_mb) {
        card.append(meter("Device RAM", s.ram.usage, `${gb(s.ram.used_mb)} of ${gb(s.ram.total_mb)}`));
        if (Number.isFinite(s.app?.pss_mb)) card.append(el("small", "", `App process: ${Math.round(s.app.pss_mb)} MB RAM${Number.isFinite(s.app.cpu_percent) ? ` · ${s.app.cpu_percent.toFixed(1)}% of one CPU core` : ""} (WebView separate)`));
        if (s.cpu) card.append(meter("CPU", s.cpu.usage, s.cpu.temp_c == null ? `${Math.round(s.cpu.usage || 0)}%` : window.showTemp(s.cpu.temp_c)));
        for (const g of s.gpus || []) card.append(meter(g.name.replace(/NVIDIA GeForce |AMD /, ""), g.usage, g.memory_total_mb ? `${gb(g.memory_used_mb)} of ${gb(g.memory_total_mb)}${g.temp_c == null ? "" : ` · ${window.showTemp(g.temp_c)}`}` : `${Math.round(g.usage || 0)}%`));
      }
      if (s.disk && s.disk.total_mb) card.append(meter("Storage", 100 * s.disk.used_mb / s.disk.total_mb, `${gb(s.disk.used_mb)} of ${gb(s.disk.total_mb)}`));
      if (d.online && (d.mine || (d.share && d.share.storage))) { const row = el("div", "tool-actions"); row.append(button("Files", "", () => browseFiles(d, [""]))); card.append(row); }
      if (!d.laptop && d.mine && !data.host) card.append(lendControls(d));
      if (!d.laptop && !d.mine) card.append(el("small", "", `Lending: ${["ram", "vram", "storage"].filter((k) => d.share && d.share[k]).join(", ").toUpperCase() || "nothing"}`));
      if (!d.laptop && d.mine) {
        const row = el("div", "tool-actions");
        row.append(button(d.shared ? "Stop sharing" : "Share with others", "", () => { if (d.shared || confirm("Others' chats will run on this computer, and it could read them. Share it?")) deviceCall(`/api/devices/${d.id}`, { method: "POST", body: JSON.stringify({ shared: !d.shared }) }).then(loadDevices).catch(fail); }),
          button("Remove", "deny", () => { if (confirm(`Remove ${d.name}?`)) deviceCall(`/api/devices/${d.id}`, { method: "DELETE" }).then(loadDevices).catch(fail); }));
        card.append(row);
      } else if (!d.laptop && data.host) {
        const row = el("div", "tool-actions");
        row.append(button("Remove", "deny", () => { if (confirm(`Remove ${d.name}?`)) deviceCall(`/api/devices/${d.id}`, { method: "DELETE" }).then(loadDevices).catch(fail); }));
        card.append(row);
      }
      root.append(card);
    }
    // Users choose where their own chats run. The host picks with the model list in Controls.
    const select = $("compute-select"), options = [["", "The host's computer"]];
    for (const d of data.devices) if (d.online && !d.laptop) for (const m of d.models || []) options.push([`${d.id}::${m.id}`, `${d.name}: ${m.name}`]);
    $("compute-row").hidden = data.host || options.length < 2;
    select.replaceChildren(...options.map(([value, text]) => Object.assign(el("option", "", text), { value })));
    select.value = (hub.prefs && hub.prefs.compute) || "";
  }
  $("compute-select").onchange = (e) => api("prefs", { method: "POST", body: { compute: e.target.value } }).then((p) => { hub.prefs = p; toast(e.target.value ? "Your chats now run on that computer." : "Your chats run on the host's computer."); }).catch(fail);
  $("device-add").onclick = async () => {
    try {
      const data = await deviceCall("/api/devices/code", { method: "POST" });
      const box = $("device-code");
      box.hidden = false;
      box.replaceChildren(
        el("div", "", `A Windows computer: open ${data.setup} in a browser there and run the file it downloads. It needs Python.`),
        el("div", "", "An Android phone: "), Object.assign(el("a", "", "get the Android app"), { href: data.android }),
        el("div", "", `then in that app enter server ${data.server} and code ${data.code}. The code works once, for 10 minutes.`));
    } catch (error) { fail(error); }
  };
  // The Devices screen, and Home (its device line and the laptop's Training card keep moving).
  setInterval(() => { if (!document.hidden && ($("devices-list").offsetParent || $("ram-value").offsetParent)) loadDevices(); }, 15000);

  // -- messages from the laptop -------------------------------------------------------------------
  document.addEventListener("canvas-message", (event) => {
    const m = event.detail;
    switch (m.type) {
      case "hello":
        hub.clientId = m.client_id;
        if (m.chats) hub.chats = m.chats;
        if (m.prefs) { hub.prefs = m.prefs; showAvatar(); showPrefs(); applyBackground(m.prefs.background); renderBackgroundForm(); }
        clearLiveThinking(); endStream(); loadBugs();
        renderChats(); renderOptions(); loadCollective(); loadFiles(); loadCommands(); loadDevices(); loadPhoneLinks();
        hub.taskPlans = m.task_plans || {}; renderLivePlan(); showWorkPrefs();
        $("plans").replaceChildren(); (m.plans || []).forEach(showPlan);
        (m.questions || []).forEach(showQuestion);
        { const snapshot = m.canvas || m.snapshot; if (snapshot && snapshot.tool && (!hub.tool || hub.tool.id !== snapshot.tool.id)) { showTool(snapshot.tool); setExpanded(false); } }
        break;
      case "chats":
        hub.chats = m.chats; renderChats(); renderLivePlan();
        $("plans").querySelectorAll("[data-chat]").forEach((card) => { card.hidden = card.dataset.chat !== hub.chats.active; });
        if (m.history) { clearLiveThinking(); endStream(); window.showHistory(m.history); }
        break;
      case "thinking": if (m.chat_id === hub.chats.active) showLiveThinking(m.text); break;
      case "open_link": showLink(m); break;
      case "chat_delta": if (!m.chat_id || m.chat_id === hub.chats.active) streamReply(m); break;
      case "bugs": loadBugs(); break;
      case "end_call": if (talking) document.dispatchEvent(new Event("end-call")); break;  // wake words switched off
      case "chat": if (m.role === "assistant" || m.role === "system") { clearLiveThinking(); endStream(); } break;
      case "agent_status":
        hub.agentBusy = m.status !== "idle";
        renderLivePlan();
        if (!hub.agentBusy) { clearLiveThinking(); endStream(); showLiveTokens({}); }
        break;
      case "tokens_live": if (m.turn !== undefined) showLiveTokens(m); break;
      case "task_plan": if (m.plan) hub.taskPlans[m.chat_id] = m.plan; else delete hub.taskPlans[m.chat_id]; renderLivePlan(); break;
      case "commands_changed": loadCommands(); break;
      case "open_section": { const card = $("phone-card"); if (card) card.scrollIntoView({ block: "start" }); break; }
      case "prefs": hub.prefs = m.prefs; showWorkPrefs(); showAvatar(); showPrefs(); applyBackground(m.prefs.background); renderBackgroundForm(); renderOptions(); break;
      case "tools": loadCollective(); break;
      case "assets": renderFiles(m.assets); break;
      case "plan_request": showPlan(m); break;
      case "approval_request": showApproval(m); break;
      case "media_progress": showMediaProgress(m); break;
      case "approval_resolved": { const card = document.getElementById(`approval-${m.id}`); if (card) card.remove(); break; }
      case "plan_resolved": { const card = document.querySelector(`[data-plan="${m.id}"]`); if (card) card.remove(); break; }
      case "question_request": showQuestion(m); break;
      case "question_resolved": { const card = document.querySelector(`[data-question="${m.id}"]`); if (card) card.remove(); break; }
      case "tool_loaded": window.selectScreen("tools"); showTool(m.snapshot.tool); break;
      case "sync": toTool({ type: "apply", patch: m.snapshot.state, replace: true, source: "sync" }); break;
      case "patch": if (m.origin !== hub.clientId) toTool({ type: "apply", patch: m.patch, source: m.source }); break;
      case "invoke_action": toTool({ type: "action", name: m.name, args: m.args, callId: m.call_id }); break;
      default:
    }
  });
  window.activeChatId = () => hub.chats.active;

  // -- the line to Claude -----------------------------------------------------------------------
  let claudeOn = false;
  const baseOptions = window.chatOptions;
  window.chatOptions = () => ({ ...(baseOptions ? baseOptions() : {}), ...(claudeOn ? { claude: true } : {}) });
  $("option-claude").onclick = () => {
    claudeOn = !claudeOn;
    $("option-claude").setAttribute("aria-pressed", String(claudeOn));
    $("option-claude").classList.toggle("active", claudeOn);
  };
  document.addEventListener("canvas-message", (event) => {
    if (event.detail.type === "hello" && event.detail.claude) {
      const c = event.detail.claude;
      $("option-claude").hidden = !c.enabled;
      if (!c.enabled && claudeOn) $("option-claude").click();
      $("option-claude").title = c.limit ? `${c.remaining.toLocaleString()} of ${c.limit.toLocaleString()} left today` : "";
    }
  });

  // -- themes -----------------------------------------------------------------------------------
  const THEMES = { "Standard": ["", "system", { type: "default" }], "Shared Canvas": ["#22d3ee", "dark", ["#030d2e", "#2e1065"]], "Midnight": ["#818cf8", "dark", ["#030712", "#1e1b4b"]],
    "Ocean": ["#38bdf8", "dark", ["#082f49", "#0c4a6e"]], "Forest": ["#34d399", "dark", ["#022c22", "#14532d"]], "Sunset": ["#fb923c", "dark", ["#431407", "#7c2d12"]],
    "Rose": ["#fb7185", "dark", ["#4c0519", "#881337"]], "Black": ["#a1a1aa", "dark", { type: "black" }], "Light": ["#6d5efc", "light", { type: "white" }] };
  const themeSelect = $("theme-select");
  themeSelect.replaceChildren(el("option", "", "Choose a look…"), ...Object.keys(THEMES).map((name) => el("option", "", name)));
  themeSelect.onchange = () => {
    const theme = THEMES[themeSelect.value];
    if (!theme) return;
    const background = Array.isArray(theme[2]) ? { type: "gradient", shape: "linear", angle: 135, stops: [{ color: theme[2][0], at: 0 }, { color: theme[2][1], at: 100 }] } : theme[2];
    api("prefs", { method: "POST", body: { accent: theme[0], mode: theme[1], background } }).catch(fail);
    themeSelect.selectedIndex = 0;
  };
  $("accent-color").onchange = (e) => api("prefs", { method: "POST", body: { accent: e.target.value } }).catch(fail);
})();

// A new version on the laptop: this page just becomes it, unless you're partway through typing something.
(() => {
  let mine = null;
  async function check() {
    if (document.hidden) return;
    try {
      const { build } = await (await fetch("/api/build", { cache: "no-store" })).json();
      if (mine === null) mine = build;
      else if (build !== mine && !(document.getElementById("prompt") || {}).value) location.reload();
    } catch { /* the laptop's off: try again later */ }
  }
  check();
  setInterval(check, 60000);
  document.addEventListener("visibilitychange", check);
})();

const byId = (id) => document.getElementById(id);
function newDeviceId() {
  try {
    const uuid = globalThis.crypto?.randomUUID?.();
    if (uuid) return `phone-${uuid}`;
  } catch {}
  return `phone-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}
function storedDeviceId() {
  // A browser that blocks storage must not stop the whole page from working.
  try {
    const id = localStorage.getItem("agentMobileDevice") || newDeviceId();
    localStorage.setItem("agentMobileDevice", id);
    return id;
  } catch { return newDeviceId(); }
}
const state = { role: "", account: null, telemetry: null, chat: null, device: storedDeviceId(), busy: false, revoked: false, recorder: null, chunks: [], lastSentText: "", modelOptions: new Map(), gateway: null, reconnectTimers: {}, speeds: [], timeoutChoice: {}, authMode: "signin" };

function headers(json = false) { return json ? { "Content-Type": "application/json" } : {}; }
async function api(path, options = {}) {
  const response = await fetch(path, { credentials: "same-origin", ...options, headers: { ...headers(Boolean(options.body)), ...(options.headers || {}) } });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Server returned ${response.status}`);
  return data;
}
async function getTicket(role, deviceId) {
  return api("/api/ws-ticket", { method: "POST", body: JSON.stringify({ role, ...(deviceId ? { device_id: deviceId } : {}) }) });
}
window.showToast = showToast;
// sendPrompt is a global function, so tools and the review card can already call it as window.sendPrompt.
// A phone with the screen off or the page hidden stops asking the laptop to measure itself.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { const socket = state.telemetry; state.telemetry = null; if (socket) socket.close(); }
  else if (state.chat && !state.telemetry) openTelemetry().catch(() => {});
});
window.addBubble = addBubble;
window.voice = voice;
// Said during a call, these end it instead of going to the AI.
// "end the call", "Loona, can you hang up", "ok bye". Only short sayings, so a question about calls still goes to the AI.
function wantsToHangUp(said) {
  const words = String(said || "").toLowerCase().replace(/[^a-z' ]+/g, " ").replace(/\s+/g, " ").trim();
  if (!words || words.split(" ").length > 9) return false;
  return /\b(?:end|stop|finish|close|quit|leave|exit|cancel|turn off|hang up on)\b(?: (?:the|this|our|my|a|talk|voice))* (?:call|talking|talk mode|conversation|chat)\b/.test(words)
    || /\bhang (?:it )?up\b/.test(words)
    || /^(?:(?:ok(?:ay)?|alright|thanks|thank you|that's all|that's it|i'm done)[ ,]*)*(?:good ?bye|bye(?: bye)?|see you|see ya|later)(?: \w+)?$/.test(words);
}
// Ending a call stops the microphone at once, even halfway through a sentence.
window.stopVoice = () => { cancelNativeTalk(); if (state.recordMode === "talk" && state.recorder && state.recorder.state !== "inactive") { state.dropRecording = true; state.recorder.stop(); } };
function showToast(text) { const toast = byId("toast"); toast.textContent = text; toast.classList.add("show"); clearTimeout(showToast.timer); showToast.timer = setTimeout(() => toast.classList.remove("show"), 2600); }
function wsUrl(path, ticket) { const url = new URL(path, location.href); url.protocol = location.protocol === "https:" ? "wss:" : "ws:"; url.searchParams.set("ticket", ticket); return url; }

async function connect(snapshot = null) {
  snapshot = snapshot || await api("/api/status");
  state.account = snapshot.account || { role: "host" };
  state.role = state.account.role;
  renderStatus(snapshot);
  byId("pairing").hidden = true; byId("app").hidden = false;
  const host = state.role === "host";
  byId("app").classList.toggle("user-mode", !host);
  byId("host-label").textContent = host ? "Host / admin" : "User";
  byId("account-name").textContent = state.account.username || "Host";
  document.querySelector('[data-tab="controls"]').hidden = !host;
  byId("users-nav").hidden = !host;
  document.querySelector('[data-go="controls"]').hidden = !host;
  document.querySelector(".avatar").hidden = !host;
  byId("stop-main").hidden = !host;
  selectScreen("home");
  consumePetTalk();
  showLegacyUpdate();
  setOnline();
  const jobs = [openTelemetry(), openChat()];
  if (host) jobs.push(loadModels(), loadThinking(), openMobileChannel(), refreshActions(), refreshUsers());
  const results = await Promise.allSettled(jobs);
  if (results.some((result) => result.status === "rejected")) showToast("Connected with a few features unavailable. Check the server log.");
  if (host) {
    if (state.actionsTimer) clearInterval(state.actionsTimer);
    state.actionsTimer = setInterval(() => { if (!document.hidden && byId("actions").offsetParent) refreshActions(); }, 3000);
    if (state.usersTimer) clearInterval(state.usersTimer);
    state.usersTimer = setInterval(() => { if (!document.hidden && byId("users-list").offsetParent) refreshUsers({ background: true }); }, 10000);
  }
  updateCredits(snapshot.account);
}
function setOnline() {
  const chatOnline = state.chat?.readyState === WebSocket.OPEN;
  const hostOnline = state.telemetry?.readyState === WebSocket.OPEN;
  const pill = document.querySelector(".connection-pill");
  pill.classList.toggle("offline", !chatOnline);
  byId("connection-label").textContent = chatOnline ? "Connected" : hostOnline ? "Chat reconnecting" : "Reconnecting";
  byId("stop-main").disabled = !chatOnline || state.role !== "host";
  byId("chat-connection").hidden = !state.account || chatOnline;
  byId("chat-connection-text").textContent = hostOnline ? "Host online. Reconnecting to chat." : "Chat is offline. Your draft is kept here.";
  byId("chat-retry").disabled = !!state.chatOpening;
  updateComposer();
}
function updateComposer() {
  const text = byId("prompt").value.trim();
  const command = /^\/[a-zA-Z]+(\s|$)/.test(text);
  byId("send").disabled = !state.account || !text || (state.busy && !command) || !!state.pendingChat || state.chat?.readyState !== WebSocket.OPEN;
  byId("cancel-chat").hidden = !state.account || !state.busy;
}
function updateCredits(account = state.account) {
  if (!account || account.role !== "user") { byId("user-credits").hidden = true; return; }
  byId("user-credits").hidden = false;
  byId("user-credits").textContent = `Reply tokens today: ${Number(account.used_tokens || 0).toLocaleString()} / ${Number(account.daily_limit || 0).toLocaleString()} · ${Number(account.remaining_tokens || 0).toLocaleString()} remaining`;
  state.creditsAccount = account;
  state.account = { ...state.account, ...account };
}
async function openTelemetry() {
  if (document.hidden || state.revoked || !state.account) return;
  try {
    const { ticket } = await getTicket("telemetry");
    if (document.hidden || state.revoked || state.telemetry) return;
    const socket = new WebSocket(wsUrl("/ws/telemetry", ticket)); state.telemetry = socket;
    socket.onmessage = (e) => { try { renderStatus(JSON.parse(e.data)); } catch {} };
    socket.onopen = () => setOnline(true);
    socket.onclose = () => { if (state.telemetry === socket) { state.telemetry = null; setOnline(false); if (!document.hidden) reconnect(openTelemetry); } };
    socket.onerror = () => socket.close();
  } catch (error) { reconnect(openTelemetry); throw error; }
}
async function openChat() {
  if (state.revoked || !state.account || state.chatOpening || state.chat?.readyState === WebSocket.CONNECTING || state.chat?.readyState === WebSocket.OPEN) return;
  state.chatOpening = true;
  setOnline();
  try {
    const { ticket } = await getTicket("canvas");
    if (state.revoked || !state.account) return;
    const socket = new WebSocket(wsUrl("/ws/canvas", ticket)); state.chat = socket;
    socket.onmessage = (e) => { try { const message = JSON.parse(e.data); if (message.type === "access_revoked") { showLogin(message.reason); return; } onChat(message); } catch {} };
    socket.onopen = () => { setOnline(true); byId("agent-status").textContent = "Connected"; updateComposer(); };
    socket.onclose = () => { if (state.chat === socket) { state.chat = null; failPendingChat('Connection lost. Your draft is kept; retry when connected.'); state.busy = false; setOnline(false); if (!state.revoked) reconnect(openChat); } };
    socket.onerror = () => socket.close();
  } catch (error) { reconnect(openChat); throw error; }
  finally { state.chatOpening = false; setOnline(); }
}
async function openMobileChannel() {
  try {
    const { ticket } = await getTicket("mobile", state.device);
    const socket = new WebSocket(wsUrl("/ws/mobile", ticket)); state.mobile = socket;
    socket.onmessage = (e) => {
      const message = JSON.parse(e.data);
      if (message.type === "action_pending") refreshActions();
      else if (message.type === "action_denied") refreshActions();
      else if (message.type === "execute_approved_action") showToast("Approved action is ready for the phone accessibility bridge.");
      else if (message.type === "stop") { socket.send(JSON.stringify({ type: "ping" })); showToast("Emergency stop received."); refreshActions(); }
    };
    socket.onclose = () => { if (state.mobile === socket) reconnect(openMobileChannel); };
    socket.onerror = () => socket.close();
  } catch (error) { reconnect(openMobileChannel); throw error; }
}
function reconnect(fn) {
  const key = fn.name;
  clearTimeout(state.reconnectTimers[key]);
  state.reconnectTimers[key] = setTimeout(() => {
    if (!state.account || state.revoked) return;
    Promise.resolve().then(fn).catch(() => reconnect(fn));
  }, 1400);
}

function showTemp(celsius) {
  if (celsius == null) return "Temp N/A";
  return window.tempUnit === "F" ? `${Math.round(celsius * 9 / 5 + 32)}°F` : `${Math.round(celsius)}°C`;
}
window.showTemp = showTemp;
function renderStatus(d) {
  const gpu = d.gpu;
  byId("gpu-value").textContent = gpu ? `${gpu.gpu_usage_percent}%` : "N/A";
  byId("gpu-sub").textContent = gpu ? `${gpu.vram_used_mb}/${gpu.vram_total_mb} MB · ${showTemp(gpu.temperature_c)}` : "GPU telemetry unavailable · Temp N/A";
  byId("gpu-bar").style.width = `${gpu?.gpu_usage_percent || 0}%`;
  byId("cpu-value").textContent = d.cpu_percent == null ? "N/A" : `${Math.round(d.cpu_percent)}%`;
  byId("cpu-sub").textContent = `System load · ${showTemp(d.cpu_temperature_c)}`;
  byId("cpu-bar").style.width = `${d.cpu_percent || 0}%`;
  byId("ram-value").textContent = d.ram_used_mb == null ? "N/A" : `${Math.round(d.ram_percent)}%`;
  byId("ram-sub").textContent = d.ram_used_mb == null ? "RAM unavailable · Temp N/A" : `${d.ram_used_mb}/${d.ram_total_mb} MB · ${showTemp(d.ram_temperature_c)}`;
  byId("ram-bar").style.width = `${d.ram_percent || 0}%`;
  byId("speed-value").innerHTML = `${d.tokens_per_second || 0} <em>tok/s</em>`;
  byId("speed-sub").textContent = d.last_tokens_per_second ? `Last reply: ${d.last_tokens_per_second} tok/s (est.)` : "No replies yet";
  state.speeds = [...state.speeds, d.tokens_per_second || 0].slice(-8);
  const fastest = Math.max(...state.speeds, 1);
  [...document.querySelectorAll(".sparkline i")].forEach((bar, index) => { const speed = state.speeds[state.speeds.length - 8 + index] || 0; bar.style.height = `${Math.max(8, speed / fastest * 100)}%`; });
  byId("updated-at").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const history = byId("token-history");
  if (d.token_history?.length) history.replaceChildren(...d.token_history.slice(-32).map((text) => { const chip = document.createElement("span"); chip.className = "token-chip"; chip.textContent = text; return chip; }));
}
async function loadModels() {
  const [groups, gateway] = await Promise.all([api("/api/canvas/models"), api("/api/canvas/gateway")]);
  const select = byId("model-select"); select.replaceChildren(); state.modelOptions.clear();
  // Your signed-in Claude, ChatGPT and Gemini accounts go together in one group of their own, above the API ones.
  const accounts = groups.filter((g) => g.account);
  for (const brand of [...new Set(accounts.map((g) => g.brand_group || "Your AI accounts"))]) {  // one group per company
    const optgroup = document.createElement("optgroup"); optgroup.label = brand;
    for (const group of accounts.filter((g) => (g.brand_group || "Your AI accounts") === brand)) for (const model of group.models || []) {
      const key = JSON.stringify([group.provider, model.id]); state.modelOptions.set(key, { provider: group.provider, model: model.id, label: model.label || model.id });
      const option = document.createElement("option"); option.value = key;
      option.textContent = `${model.short || model.label || model.id}${group.reachable ? "" : ` · ${group.error || "not signed in"}`}`;
      option.disabled = !group.reachable; optgroup.append(option);
    }
    select.append(optgroup);
  }
  for (const group of groups.filter((g) => !g.account)) {
    const optgroup = document.createElement("optgroup"); optgroup.label = group.label || group.provider;
    if (!group.models?.length) {
      const option = document.createElement("option"); option.textContent = group.reachable ? "No models found" : `${group.error || "Provider unavailable"}`; option.disabled = true; optgroup.append(option);
    }
    for (const model of group.models || []) {
      const key = JSON.stringify([group.provider, model.id]); state.modelOptions.set(key, { provider: group.provider, model: model.id, label: model.label || model.id });
      const option = document.createElement("option"); option.value = key;
      option.textContent = `${model.label || model.id}${model.loaded === true ? " · loaded" : ""}${group.reachable ? "" : " · unavailable"}`;
      option.disabled = !group.reachable; optgroup.append(option);
    }
    select.append(optgroup);
  }
  if (!state.modelOptions.size) { const option = document.createElement("option"); option.value = ""; option.textContent = "No models discovered"; select.append(option); }
  state.gateway = gateway; applyGateway(gateway);
  byId("load-model").disabled = !state.modelOptions.size || !state.modelOptions.has(select.value);
}
function applyGateway(gateway) {
  if (!gateway) return;
  state.gateway = gateway;
  const selection = gateway.selection || {};
  const selected = selection.kind === "model" ? JSON.stringify([selection.provider, selection.model]) : "";
  if (selected && state.modelOptions.has(selected)) byId("model-select").value = selected;
  if (selection.kind === "model") {
    byId("model-title").textContent = state.modelOptions.get(selected)?.label || selection.model;  // "Claude: Work · Opus", not "opus"
    byId("model-subtitle").textContent = `${gateway.providers?.[selection.provider]?.kind || selection.provider} · ${selection.status || "ready"}`;
  } else if (selection.kind === "profile") {
    byId("model-title").textContent = `${selection.profile} profile`;
    byId("model-subtitle").textContent = "The laptop picks the model for each request";
  }
  byId("load-model").disabled = !state.modelOptions.has(byId("model-select").value);
}
async function loadThinking() {
  const data = await api("/api/canvas/thinking");
  byId("thinking-select").value = data.thinking || "medium";
}
async function setThinking() {
  const thinking = byId("thinking-select").value;
  try {
    const data = await api("/api/canvas/thinking", { method: "POST", body: JSON.stringify({ thinking }) });
    byId("thinking-select").value = data.thinking || thinking;
    showToast(`Thinking level set to ${byId("thinking-select").value}.`);
  } catch (error) {
    showToast(error.message);
    loadThinking().catch(() => {});
  }
}
function addEntry(entry) {
  if (!drawingHistory) {
    chatHistory.push(entry);
    if (chatHistory.length - historyStart > 80) { historyPage(Math.max(0, chatHistory.length - 80)); return; }
  }
  const role = entry.role === "system" ? "error" : entry.role;
  const bubble = addBubble(role, entry.display || entry.text || entry.content || "");
  if (window.decorateBubble) window.decorateBubble(bubble, entry);
  byId("messages").scrollTop = byId("messages").scrollHeight;
  return bubble;
}
let chatHistory = [], historyStart = 0, drawingHistory = false;
function historyPage(start) {
  historyStart = Math.max(0, start);
  byId("messages").replaceChildren();
  const nav = document.createElement('div'); nav.className = 'history-navigation';
  if (historyStart > 0) { const older = document.createElement('button'); older.textContent = '← Older messages'; older.onclick = () => historyPage(historyStart - 80); nav.append(older); }
  if (historyStart + 80 < chatHistory.length) { const newer = document.createElement('button'); newer.textContent = 'Newer messages →'; newer.onclick = () => historyPage(Math.min(historyStart + 80, Math.max(0, chatHistory.length - 80))); nav.append(newer); }
  byId('messages').append(nav);
  drawingHistory = true;
  for (const entry of chatHistory.slice(historyStart, historyStart + 80)) addEntry(entry);
  drawingHistory = false;
  if (!chatHistory.length) byId('messages').append(chatEmptyState());  // a new chat isn't a blank box: say what to try
}
const STARTERS = ["What can you do?", "Remind me to stretch at 7pm", "Check my laptop's battery", "Make me a packing list as a PDF"];
function chatEmptyState() {
  const box = document.createElement('div'); box.className = 'chat-empty';
  const icon = document.createElement('span'); icon.innerHTML = '<i data-icon="chat"></i>';
  const title = document.createElement('b'); title.textContent = 'Start a conversation';
  const hint = document.createElement('small'); hint.textContent = 'Type below, or tap one to try it:';
  const tries = document.createElement('div'); tries.className = 'chat-starters';
  for (const text of STARTERS) {
    const b = document.createElement('button'); b.type = 'button'; b.textContent = text;
    b.onclick = () => { const p = byId('prompt'); p.value = text; p.dispatchEvent(new Event('input', { bubbles: true })); p.focus(); };
    tries.append(b);
  }
  box.append(icon, title, hint, tries);
  window.fillIcons?.(box);
  return box;
}
window.showHistory = (history) => {
  chatHistory = [...(history || [])];
  historyPage(Math.max(0, chatHistory.length - 80));
};
window.canvasSend = (message) => {
  if (state.chat?.readyState !== WebSocket.OPEN) return false;
  try { state.chat.send(JSON.stringify(message)); return true; } catch { return false; }
};
function emptyMessages() { const empty = document.querySelector(".chat-empty"); if (empty) empty.remove(); }
function addBubble(kind, text) { emptyMessages(); const node = document.createElement("div"); node.className = `bubble ${kind}`; node.textContent = text; if (kind === "user" && window.myAvatar) { const pic = document.createElement("img"); pic.className = "bubble-avatar"; pic.src = window.myAvatar; pic.alt = ""; node.prepend(pic); } byId("messages").append(node); byId("messages").scrollTop = byId("messages").scrollHeight; return node; }
function sendPrompt(text = byId("prompt").value.trim(), reviewed = false) {
  const command = /^\/[a-zA-Z]+(\s|$)/.test(text);
  if (!text || state.pendingChat) return;
  if (!byId('prompt').value.trim()) { byId('prompt').value = text; fitPrompt(); }
  if (!state.chat || state.chat.readyState !== WebSocket.OPEN || (state.busy && !command)) { showToast('Not sent. Your draft is kept.'); return; }
  if (!reviewed && !command && window.reviewFirst && window.reviewFirst()) { window.showReview(text); updateComposer(); return; }
  const options = window.chatOptions ? window.chatOptions() : {};
  const fingerprint = JSON.stringify([text, options]);
  const message = state.retryChat?.fingerprint === fingerprint ? state.retryChat.message : { type: 'chat', message_id: newDeviceId(), text, ...options };
  state.retryChat = { fingerprint, message };
  state.pendingChat = { message, draft: byId('prompt').value, timer: setTimeout(() => failPendingChat('No receipt yet. Your draft is kept; you can retry safely.'), 30000) };
  updateComposer();
  try { state.chat.send(JSON.stringify(message)); } catch { failPendingChat('Not sent. Your draft is kept.'); }
}
function failPendingChat(error) {
  if (!state.pendingChat) return;
  clearTimeout(state.pendingChat.timer); state.pendingChat = null;
  showToast(error); updateComposer();
}
function onChat(message) {
  document.dispatchEvent(new CustomEvent("canvas-message", { detail: message }));
  if (message.type === 'chat_ack') {
    const pending = state.pendingChat;
    if (!pending || pending.message.message_id !== message.message_id) return;
    if (!message.ok) { failPendingChat(message.error || 'Not accepted. Your draft is kept.'); return; }
    clearTimeout(pending.timer); state.pendingChat = null; state.retryChat = null;
    if (byId('prompt').value === pending.draft) { byId('prompt').value = ''; fitPrompt(); }
    window.chatAccepted?.(pending.message); updateComposer();
  } else if (message.type === 'save_status') {
    if (message.error) showToast('Saving failed. Changes are kept in memory and will retry.');
  } else if (message.type === "hello") {
    window.showHistory?.(message.history || []);
    applyGateway(message.gateway);
    if (message.settings?.thinking) byId("thinking-select").value = message.settings.thinking;
    state.busy = Boolean(message.agent?.status && message.agent.status !== "idle");
    byId("agent-status").textContent = message.agent?.detail || (state.busy ? message.agent?.status : "Ready");
    updateComposer();
  } else if (message.type === "chat") {
    if (message.chat_id && window.activeChatId && message.chat_id !== window.activeChatId()) return;
    addEntry(message);
    if (message.role === "assistant" && byId("speak").checked && "speechSynthesis" in window) { const utterance = new SpeechSynthesisUtterance(message.text || ""); utterance.onend = () => document.dispatchEvent(new Event(message.end_call && window.talkOn && window.talkOn() ? "end-call" : "reply-spoken")); speechSynthesis.speak(utterance); }
    else if (message.role === "assistant" && message.end_call && window.talkOn && window.talkOn()) document.dispatchEvent(new Event("end-call"));
    else if (message.role === "assistant" && nativePhoneTools && window.talkOn?.()) document.dispatchEvent(new Event("native-talk-response"));  // the AI said goodbye: hang up
    if (message.role === "assistant" || message.role === "system") { state.busy = false; updateComposer(); }
  } else if (message.type === "agent_status") {
    state.busy = message.status !== "idle";
    byId("agent-status").textContent = message.detail || (state.busy ? message.status : "Ready");
    if (message.usage) updateCredits(message.usage);
    updateComposer();
  } else if (message.type === "gateway") {
    applyGateway(message.gateway);
  } else if (message.type === "settings" && message.settings?.thinking) {
    byId("thinking-select").value = message.settings.thinking;
  } else if (message.type === "bridge_error" || message.type === "error") {
    addBubble("error", message.error || "The laptop agent connection failed."); state.busy = false; updateComposer();
  }
}
function actionName(action = {}) {
  if (action.kind === "launch_app") return `Launch ${action.package}`;
  if (action.kind === "tap") return `Tap at ${(action.x * 100).toFixed(0)}%, ${(action.y * 100).toFixed(0)}%`;
  if (action.kind === "scroll") return `Scroll ${action.direction}`;
  if (action.kind === "type_text") return `Type “${action.text}”`;
  return "Device action";
}
async function refreshActions() {
  try {
    const { actions } = await api("/api/actions/pending"); const root = byId("actions"); root.replaceChildren();
    if (!actions?.length) { const empty = document.createElement("div"); empty.className = "empty-state"; empty.textContent = "No actions waiting for approval."; root.append(empty); return; }
    for (const item of actions) {
      const card = document.createElement("div"); card.className = "action-item";
      const title = document.createElement("strong"); title.textContent = actionName(item.action); card.append(title);
      const details = document.createElement("p"); details.textContent = `${item.rationale} · ${item.device_id}`; card.append(details);
      const buttons = document.createElement("div"); buttons.className = "action-buttons";
      const allow = document.createElement("button"); allow.className = "allow"; allow.textContent = "Allow once"; allow.onclick = () => decide(item.action_id, true);
      const deny = document.createElement("button"); deny.className = "deny"; deny.textContent = "Deny"; deny.onclick = () => decide(item.action_id, false);
      buttons.append(allow, deny); card.append(buttons); root.append(card);
    }
  } catch {}
}
async function decide(actionId, allowed) {
  try { await api(`/api/actions/${actionId}/${allowed ? "approve" : "deny"}`, { method: "POST" }); showToast(allowed ? "Action approved once." : "Action denied."); await refreshActions(); }
  catch (error) { showToast(error.message); }
}
async function refreshUsers({ background = false } = {}) {
  if (state.role !== "host") return;
  const root = byId("users-list");
  const editing = () => root.contains(document.activeElement) && document.activeElement.matches("input, select");
  const reviewing = () => background && root.querySelector("details[open]");
  // Rebuilding user cards destroys open panels. Check again after fetch in case one opened mid-request.
  if (reviewing() || editing()) return;
  try {
    const { users } = await api("/api/admin/users");
    if (reviewing() || editing()) return;
    root.replaceChildren();
    if (window.addPersonLimits) {  // one set of limits for all your users (and anyone who signs up later)
      const all = document.createElement("article"); all.className = "user-card";
      const head = document.createElement("div"); head.className = "user-card-top";
      const name = document.createElement("strong"); name.textContent = "Everyone"; head.append(name);
      const note = document.createElement("small"); note.className = "muted"; note.textContent = " · your AI sign-ins and agents for all your users at once";
      head.append(note); all.append(head);
      window.addPersonLimits(all, { user_id: "*", username: "everyone" });
      root.append(all);
    }
    if (!users?.length) { const empty = document.createElement("div"); empty.className = "empty-state"; empty.textContent = "Nobody has signed in yet."; root.append(empty); return; }
    for (const user of users) {
      const card = document.createElement("article"); card.className = "user-card";
      const top = document.createElement("div"); top.className = "user-card-top";
      const identity = document.createElement("div");
      const name = document.createElement("strong"); name.textContent = user.username; identity.append(name);
      const seen = document.createElement("small"); seen.textContent = `Last seen ${new Date(user.last_seen * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" })}`; identity.append(seen);
      const status = document.createElement("span"); status.className = `user-state ${user.status}${user.connected ? " online" : ""}`; status.textContent = user.connected ? "Online" : user.status.replace("_", " ");
      const timedOut = user.status === "timed_out";
      top.append(identity, status); card.append(top);
      const usage = document.createElement("p"); usage.className = "user-usage";
      usage.textContent = `Reply tokens today: ${Number(user.used_tokens || 0).toLocaleString()} / ${Number(user.daily_limit || 0).toLocaleString()} · ${Number(user.remaining_tokens || 0).toLocaleString()} left`;
      card.append(usage);
      const quota = document.createElement("div"); quota.className = "user-quota-form";
      const input = document.createElement("input"); input.type = "number"; input.min = "0"; input.max = "100000000"; input.step = "100"; input.value = user.daily_limit; input.setAttribute("aria-label", `Daily reply tokens for ${user.username}`);
      const save = document.createElement("button"); save.className = "allow"; save.textContent = "Set daily limit";
      save.onclick = async () => { const amount = Number(input.value); if (!Number.isInteger(amount) || amount < 0 || amount > 100000000) { showToast("Enter a daily limit from 0 to 100,000,000."); return; } await moderateUser(user.user_id, "quota", amount); };
      quota.append(input, save); card.append(quota);
      const claudeRow = document.createElement("div"); claudeRow.className = "claude-row";
      const claudeOn = Boolean(user.claude_enabled);
      const claudeToggle = document.createElement("button"); claudeToggle.className = claudeOn ? "deny" : "allow"; claudeToggle.textContent = claudeOn ? "Turn Claude off" : "Turn Claude on";
      claudeToggle.onclick = () => moderateUser(user.user_id, claudeOn ? "claude_off" : "claude_on");
      const claudeLimit = document.createElement("input"); claudeLimit.type = "number"; claudeLimit.min = "0"; claudeLimit.step = "100"; claudeLimit.value = user.claude_limit ?? 1000; claudeLimit.setAttribute("aria-label", `Daily Claude tokens for ${user.username}`);
      const claudeSave = document.createElement("button"); claudeSave.className = "allow"; claudeSave.textContent = "Set Claude limit";
      claudeSave.onclick = () => moderateUser(user.user_id, "claude_limit", Number(claudeLimit.value));
      const claudeUsed = document.createElement("small"); claudeUsed.textContent = `Claude API: ${claudeOn ? `${Number(user.claude_used || 0).toLocaleString()} of ${Number(user.claude_limit || 0).toLocaleString()} today` : "off"}`;
      claudeRow.append(claudeUsed, claudeToggle, claudeLimit, claudeSave); card.append(claudeRow);
      const actions = document.createElement("div"); actions.className = "user-actions";
      const kick = document.createElement("button"); kick.className = "deny"; kick.textContent = "Kick"; kick.onclick = () => moderateUser(user.user_id, "kick"); actions.append(kick);
      const length = document.createElement("select"); length.className = "user-timeout"; length.setAttribute("aria-label", `Timeout length for ${user.username}`);
      for (const [seconds, label] of [[600, "10 min"], [3600, "1 hour"], [86400, "1 day"], [604800, "1 week"]]) { const option = document.createElement("option"); option.value = seconds; option.textContent = label; length.append(option); }
      length.value = state.timeoutChoice[user.user_id] || "3600"; length.onchange = () => { state.timeoutChoice[user.user_id] = length.value; }; actions.append(length);
      const timeout = document.createElement("button"); timeout.className = "deny"; timeout.textContent = timedOut ? "End timeout" : "Time out"; timeout.onclick = () => timedOut ? moderateUser(user.user_id, "unban") : moderateUser(user.user_id, "timeout", Number(length.value)); actions.append(timeout);
      const ban = document.createElement("button"); ban.className = "deny"; ban.textContent = user.status === "banned" ? "Unban" : "Ban"; ban.onclick = () => moderateUser(user.user_id, user.status === "banned" ? "unban" : "ban"); actions.append(ban);
      const remove = document.createElement("button"); remove.className = "deny"; remove.textContent = "Remove"; remove.onclick = async () => {
        if (!confirm(`Remove ${user.username}? Their account goes, and they'd have to sign up again.`)) return;
        try { await api(`/api/admin/users/${encodeURIComponent(user.user_id)}`, { method: "DELETE" }); showToast("User removed."); await refreshUsers(); } catch (error) { showToast(error.message); }
      }; actions.append(remove);
      card.append(actions);
      if (window.addPersonLimits) window.addPersonLimits(card, user);  // helpers, giving, teams and AI sign-ins (together.js)
      root.append(card);
    }
  } catch (error) { showToast(error.message); }
}
async function moderateUser(userId, action, amount) {
  try {
    await api(`/api/admin/users/${encodeURIComponent(userId)}`, { method: "POST", body: JSON.stringify({ action, ...(amount == null ? {} : { amount }) }) });
    const done = { quota: "Daily credit limit updated.", kick: "User signed out.", timeout: "User timed out.", ban: "User banned.", unban: "Access restored." };
    showToast(done[action]);
    await refreshUsers();
  } catch (error) { showToast(error.message); }
}
async function switchModel() {
  const button = byId("load-model"); const choice = state.modelOptions.get(byId("model-select").value);
  if (!choice) return;
  button.disabled = true; button.textContent = "Switching…";
  try {
    const result = await api("/api/canvas/gateway/select", { method: "POST", body: JSON.stringify(choice) });
    applyGateway(result); showToast(`Using ${choice.model} on Shared Canvas.`);
  } catch (error) { showToast(error.message); }
  finally { button.disabled = !state.modelOptions.has(byId("model-select").value); button.textContent = "Use selected model"; }
}
async function stopAll() {
  try {
    if (state.chat?.readyState === WebSocket.OPEN) state.chat.send(JSON.stringify({ type: "cancel" }));
    state.busy = false; updateComposer(); showToast("Your request was cancelled.");  // this device's own: the laptop carries on with what it's doing
  }
  catch (error) { showToast(error.message); }
}
const dictate = { generation: 0, request: null, mode: "idle", native: false };
const versionForUpdateNotice = Number(navigator.userAgent.match(/SharedCanvasAndroid\/(\d+)/)?.[1]);
const updateCheckButton = byId("android-update-check");
const updateStatus = byId("android-update-status");
const updateDownload = byId("android-update-download");
const installedAndroidVersion = window.SharedCanvasPhone && Number.isSafeInteger(versionForUpdateNotice) && versionForUpdateNotice > 0
  ? versionForUpdateNotice : null;
if (installedAndroidVersion) updateStatus.textContent = "Installed: Android " + installedAndroidVersion + ".";
updateCheckButton.addEventListener("click", async () => {
  updateCheckButton.disabled = true;
  updateDownload.hidden = true;
  updateStatus.textContent = "Checking your Shared Canvas server…";
  try {
    const response = await fetch("/device/app-version", { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000) });
    if (!response.ok) throw new Error("No release information");
    const { version, apk } = await response.json();
    if (!Number.isSafeInteger(version) || version < 1 || apk !== "/device/android.apk") throw new Error("Invalid release information");
    if (!installedAndroidVersion) {
      updateStatus.textContent = "Latest: Android " + version + ". Open the installed Shared Canvas app to check what’s on your phone.";
    } else if (version > installedAndroidVersion) {
      updateStatus.textContent = "Android " + version + " is available. Download it, then open the completed download to install.";
      updateDownload.hidden = false;
    } else {
      updateStatus.textContent = "You’re up to date. Installed: Android " + installedAndroidVersion + ".";
    }
  } catch {
    updateStatus.textContent = "Couldn’t check for updates. Make sure your Shared Canvas server is reachable and try again.";
  } finally {
    updateCheckButton.disabled = false;
  }
});
let dismissedUpdateVersion = 0;
async function showLegacyUpdate() {
  if (!window.SharedCanvasPhone || !versionForUpdateNotice || versionForUpdateNotice >= 17) return;
  try {
    const response = await fetch("/device/app-version", { cache: "no-store", redirect: "error" });
    if (!response.ok) return;
    const { version } = await response.json();
    const banner = byId("legacy-app-update");
    const show = Number.isSafeInteger(version) && version > versionForUpdateNotice && version > dismissedUpdateVersion;
    banner.hidden = !show;
    if (!show) return;
    byId("legacy-app-update-note").textContent = "Android " + version + " is available. Download the update, then open it to install.";
    byId("legacy-app-update-later").onclick = () => { dismissedUpdateVersion = version; banner.hidden = true; };
  } catch { /* Leave chat usable if the update endpoint isn't reachable. */ }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) showLegacyUpdate(); });
const compactNoriTalk = /SharedCanvasNoriTalk\/1(?:\s|$)/.test(navigator.userAgent);
if (compactNoriTalk) document.documentElement.classList.add("nori-talk-window");
const canUseNativeDictation = /SharedCanvasPhoneDictation\/1(?:\s|$)/.test(navigator.userAgent);
const nativePhoneTools = canUseNativeDictation && Number(navigator.userAgent.match(/SharedCanvasAndroid\/(\d+)/)?.[1]) >= 11;
window.canvasNativeTalk = nativePhoneTools;
const nativeTalk = { phase: "idle", generation: 0, abort: null };
function nativeDictationAction(op) { location.assign("/device/native-dictation/" + op); }
function talkUi(phase, note) {
  nativeTalk.phase = phase;
  const panel = byId("pet-talk-panel"), action = byId("pet-talk-action");
  panel.hidden = false;
  byId("pet-talk-note").textContent = note;
  action.hidden = !["ready", "recording"].includes(phase);
  action.textContent = phase === "recording" ? "Finish and send" : "Speak";
  byId("pet-talk-close").textContent = window.talkOn?.() ? "End talk" : "Dismiss";
}
function cancelNativeTalk() {
  ++nativeTalk.generation;
  nativeTalk.abort?.abort();
  nativeTalk.abort = null;
  if (["permission", "recording", "finishing"].includes(nativeTalk.phase)) nativeDictationAction("cancel");
  nativeTalk.phase = "idle";
  byId("pet-talk-panel").hidden = true;
}
function consumePetTalk() {
  if (!nativePhoneTools || window.__sharedCanvasPendingPetTalk !== true || !state.account || state.revoked) return;
  window.__sharedCanvasPendingPetTalk = false;
  selectScreen("chat");
  if (!window.talkOn?.()) talkUi("idle", "Tap Talk to start your microphone and speak to the selected agent.");
  else if (nativeTalk.phase === "idle") talkUi("ready", "Tap Speak when you're ready.");
}
document.addEventListener("sharedcanvas-open-talk", consumePetTalk);
for (const event of ["reply-spoken", "nothing-heard", "native-talk-response"]) {
  document.addEventListener(event, () => {
    if (nativePhoneTools && window.talkOn?.() && nativeTalk.phase === "waiting") talkUi("ready", "Tap Speak to reply.");
  });
}
const inlinePhone = nativePhoneTools && /SharedCanvasInlineControls\/1(?:\s|$)/.test(navigator.userAgent);
byId("native-phone-controls").hidden = !inlinePhone;
byId("native-phone-legacy").hidden = !nativePhoneTools || inlinePhone;
byId("native-phone-help").hidden = nativePhoneTools || !/Android/i.test(navigator.userAgent);
const phoneSettingsPath = "/device/native-phone-controls/";
function renderPhoneSettings(value) {
  if (!inlinePhone || value == null || typeof value.fox !== "boolean" || typeof value.dictation !== "boolean" ||
      typeof value.overlayAllowed !== "boolean") return;
  for (const [name, checked] of [["fox", value.fox], ["dictation", value.dictation]]) {
    const control = byId("phone-" + name + "-switch");
    control.setAttribute("aria-checked", String(checked));
    control.setAttribute("aria-disabled", "false");
    control.href = phoneSettingsPath + name + (checked ? "-off" : "-on");
  }
  byId("phone-fox-help").textContent = value.overlayAllowed ? "Show Nori over compatible apps. Tap Nori to open Talk." :
    "Android overlay permission is needed first. Allow it, then return and turn this switch on.";
  byId("phone-dictation-setup").hidden = !value.dictation;
}
for (const id of ["phone-fox-switch", "phone-dictation-switch"]) {
  byId(id).addEventListener("click", event => {
    if (!inlinePhone || event.currentTarget.getAttribute("aria-disabled") === "true") event.preventDefault();
  });
}
document.addEventListener("sharedcanvas-phone-settings", event => renderPhoneSettings(event.detail));
renderPhoneSettings(window.__sharedCanvasPhoneSettings);
byId("pet-talk-close").addEventListener("click", () => {
  if (window.talkOn?.()) document.dispatchEvent(new Event("end-call"));
  else byId("pet-talk-panel").hidden = true;
});
byId("pet-talk-action").addEventListener("click", () => voice("talk"));
document.addEventListener("screen-change", event => {
  if (event.detail?.name !== "chat" && nativePhoneTools && nativeTalk.phase !== "idle" && window.talkOn?.()) {
    document.dispatchEvent(new Event("end-call"));
  }
});

function finishDictation() {
  if (dictate.native && dictate.mode === "recording") {
    showDictation("finishing", "Wrapping up your recording.");
    nativeDictationAction("finish");
  } else if (state.recordMode === "dictate" && state.recorder?.state === "recording") state.recorder.stop();
}
document.addEventListener("sharedcanvas-native-dictation", ({ detail }) => {
  if (!canUseNativeDictation || !detail || typeof detail !== "object") return;
  if (nativePhoneTools && ["permission", "recording", "finishing"].includes(nativeTalk.phase)) {
    if (!window.talkOn?.()) return;
    if (detail.phase === "recording" && nativeTalk.phase === "permission") {
      talkUi("recording", "Listening. Finish when you're ready to send this voice turn.");
    } else if (detail.phase === "error" || detail.phase === "cancelled") {
      talkUi("ready", detail.error || "Not recording. Tap Speak to try again.");
    } else if (detail.phase === "complete" && ["recording", "finishing"].includes(nativeTalk.phase)) {
      try {
        if (detail.mime !== "audio/mp4" || typeof detail.data !== "string" || !detail.data.length || detail.data.length > 33554432) throw new Error("Invalid audio");
        const bytes = Uint8Array.from(atob(detail.data), ch => ch.charCodeAt(0));
        talkUi("transcribing", "Transcribing on your Shared Canvas host.");
        sendRecording(new Blob([bytes], { type:"audio/mp4" }), "voice.m4a", "talk", nativeTalk.generation);
      } catch { talkUi("ready", "Couldn't read that recording. Tap Speak to try again."); }
    }
    return;
  }
  if (!dictate.native) return;
  if (detail.phase === "recording" && dictate.mode === "permission") {
    showDictation("recording", "Listening. Tap Finish when done.");
  } else if (detail.phase === "cancelled") {
    dictate.native = false;
    showDictation("idle");
  } else if (detail.phase === "error") {
    dictate.native = false;
    showDictation("error", typeof detail.error === "string" ? detail.error.slice(0, 300) : "Microphone unavailable.");
  } else if (detail.phase === "complete" && ["recording", "finishing"].includes(dictate.mode)) {
    dictate.native = false;
    try {
      if (detail.mime !== "audio/mp4" || typeof detail.data !== "string" || !detail.data.length || detail.data.length > 33554432) throw new Error("Invalid audio");
      const bytes = Uint8Array.from(atob(detail.data), ch => ch.charCodeAt(0));
      sendRecording(new Blob([bytes], { type: "audio/mp4" }), "voice.m4a", "dictate");
    } catch { showDictation("error", "Couldn’t read that recording. Try again."); }
  }
});
function showDictation(mode, message) {
  dictate.mode = mode;
  const panel = byId("dictation-panel");
  panel.hidden = mode === "idle";
  panel.dataset.mode = mode;
  byId("dictation-status").textContent = message || "";
  byId("dictation-finish").hidden = mode !== "recording";
  byId("dictation-cancel").textContent = mode === "inserted" || mode === "error" ? "Dismiss" : "Cancel";
}
function cancelDictation() {
  ++dictate.generation;
  if (dictate.native) { dictate.native = false; nativeDictationAction("cancel"); }
  dictate.request?.abort();
  dictate.request = null;
  if (state.recordMode === "dictate" && state.recorder?.state === "recording") {
    state.dropRecording = true;
    state.recorder.stop();
  }
  showDictation("idle");
}
function insertDictation(words) {
  const field = byId("prompt");
  const start = field.selectionStart ?? field.value.length;
  const end = Math.max(start, field.selectionEnd ?? start);
  const prefix = field.value.slice(0, start), suffix = field.value.slice(end);
  const before = prefix && !/\s$/.test(prefix) ? " " : "";
  const after = suffix && !/^\s/.test(suffix) ? " " : "";
  const room = field.maxLength - prefix.length - suffix.length - before.length - after.length;
  const excerpt = words.slice(0, Math.max(0, room));
  if (!excerpt) {
    showDictation("error", "Your message is full. Make some space and dictate again.");
    return;
  }
  field.setRangeText(before + excerpt + after, start, end, "end");
  fitPrompt();
  updateComposer();
  showDictation("inserted", excerpt.length < words.length ? "Part of the transcript fit in your draft. Review before sending." : "Added to your draft. Edit it, then tap Send.");
}
async function sendRecording(blob, name, mode, generation = dictate.generation) {
  const isDraft = mode === "dictate";
  if (isDraft && generation !== dictate.generation) return;
  const form = new FormData(); form.append("file", blob, name);
  const localTalk = !isDraft && nativePhoneTools;
  if (localTalk && generation !== nativeTalk.generation) return;
  const controller = isDraft || localTalk ? new AbortController() : null;
  if (localTalk) nativeTalk.abort = controller;
  if (isDraft) {
    dictate.request?.abort();
    dictate.request = controller;
    showDictation("transcribing", "Turning your recording into an editable draft.");
  } else byId("voice-status").textContent = "Transcribing on the host.";
  try {
    const response = await fetch("/api/voice/transcribe", { method: "POST", credentials: "same-origin", body: form, signal: controller?.signal });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "The host couldn’t transcribe the audio.");
    const words = typeof data.text === "string" ? data.text.trim() : "";
    if (isDraft) {
      if (generation !== dictate.generation) return;
      if (words) insertDictation(words); else showDictation("error", "No words detected. Tap Dictate to try again.");
      return;
    }
    byId("voice-status").textContent = words ? "" : "I didn’t catch any words.";
    if (!window.talkOn?.() || (localTalk && generation !== nativeTalk.generation)) return;
    if (words && wantsToHangUp(words)) { document.dispatchEvent(new Event("end-call")); return; }
    if (localTalk) {
      if (words) talkUi("waiting", "Your agent is replying.");
      else talkUi("ready", "Didn't catch any words. Tap Speak to try again.");
    }
    if (words) sendPrompt(words, true); else document.dispatchEvent(new Event("nothing-heard"));
  } catch (error) {
    if (error.name === "AbortError") return;
    if (isDraft) { if (generation === dictate.generation) showDictation("error", error.message || "Couldn’t transcribe. Try again."); }
    else if (localTalk && generation === nativeTalk.generation && window.talkOn?.()) talkUi("ready", error.message || "Voice transcription failed.");
    else if (!localTalk) byId("voice-status").textContent = error.message || "Voice transcription failed.";
  } finally {
    if (isDraft && dictate.request === controller) dictate.request = null;
    if (localTalk && nativeTalk.abort === controller) nativeTalk.abort = null;
  }
}
function stopWhenQuiet(stream, recorder) {
  // Talk mode is hands-free: a pause after speaking ends the recording.
  try {
    const context = new AudioContext(), analyser = context.createAnalyser(); analyser.fftSize = 1024;
    context.createMediaStreamSource(stream).connect(analyser);
    const samples = new Float32Array(analyser.fftSize), started = performance.now(); let heard = false, quietSince = started;
    const timer = setInterval(() => {
      if (recorder.state !== "recording") { clearInterval(timer); context.close().catch(() => {}); return; }
      analyser.getFloatTimeDomainData(samples);
      const now = performance.now(), loudness = Math.sqrt(samples.reduce((sum, v) => sum + v * v, 0) / samples.length);
      if (loudness > 0.02) { heard = true; quietSince = now; }
      if ((heard && now - quietSince > 1400) || (!heard && now - started > 8000) || now - started > 30000) recorder.stop();
    }, 100);
  } catch { /* no Web Audio: tap Stop recording instead */ }
}
async function voice(mode = window.talkOn?.() ? "talk" : "dictate") {
  if (state.recorder?.state === "recording") { state.recorder.stop(); return; }
  if (state.openingMic || (mode === "dictate" && dictate.mode === "transcribing")) return;
  const isDraft = mode === "dictate";
  if (nativePhoneTools && !isDraft) {
    if (!state.account || state.revoked || !window.talkOn?.() || dictate.native) {
      if (dictate.native) talkUi("ready", "Finish or cancel your dictation first.");
      return;
    }
    if (nativeTalk.phase === "recording") {
      talkUi("finishing", "Wrapping up your recording.");
      nativeDictationAction("finish");
    } else if (["idle", "ready", "waiting"].includes(nativeTalk.phase)) {
      ++nativeTalk.generation;
      talkUi("permission", "Opening the phone microphone.");
      nativeDictationAction("start");
    }
    return;
  }
  if (nativePhoneTools && ["permission", "recording", "finishing"].includes(nativeTalk.phase)) {
    showToast("Finish or end Talk before starting dictation.");
    return;
  }
  if (isDraft && canUseNativeDictation) {
    if (dictate.native) { if (dictate.mode === "recording") finishDictation(); return; }
    ++dictate.generation;
    dictate.native = true;
    showDictation("permission", "Starting the phone’s recorder.");
    nativeDictationAction("start");
    return;
  }
  const generation = isDraft ? ++dictate.generation : null;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    state.fileVoiceMode = { mode, generation };
    byId("voice-file").click();
    return;
  }
  let stream;
  try {
    state.openingMic = true;
    if (isDraft) showDictation("permission", "Allow microphone access to start dictation.");
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    if ((isDraft && generation !== dictate.generation) || (!isDraft && !window.talkOn?.())) {
      stream.getTracks().forEach(track => track.stop()); return;
    }
    const recorder = new MediaRecorder(stream);
    const chunks = [];
    state.recorder = recorder; state.recordMode = mode; state.dropRecording = false;
    byId("voice").textContent = "Finish recording";
    if (isDraft) showDictation("recording", "Listening. Tap Finish recording when done.");
    else byId("voice-status").textContent = "Recording.";
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    recorder.onstop = async () => {
      stream.getTracks().forEach(track => track.stop());
      const drop = state.dropRecording;
      state.recorder = null; state.recordMode = null; state.dropRecording = false;
      byId("voice").replaceChildren(window.icon("mic"), " ", Object.assign(document.createElement("span"), { textContent: "Dictate" }));
      if (drop || (isDraft && generation !== dictate.generation)) return;
      if (!chunks.length) {
        if (isDraft) showDictation("error", "The recording was empty. Try again.");
        return;
      }
      const type = recorder.mimeType || chunks[0].type || "audio/webm";
      await sendRecording(new Blob(chunks, { type }), type.includes("mp4") ? "voice.m4a" : type.includes("ogg") ? "voice.ogg" : "voice.webm", mode, generation);
    };
    recorder.start();
    if (!isDraft) stopWhenQuiet(stream, recorder);
  } catch (error) {
    stream?.getTracks().forEach(track => track.stop());
    state.recorder = null; state.recordMode = null; state.dropRecording = false;
    if (isDraft) {
      if (generation === dictate.generation) showDictation("error", error.name === "NotAllowedError" ? "Microphone access was denied. Allow it in app or browser settings, then try again." : "Microphone unavailable. Check your device and try again.");
    } else showToast(error.message || "Microphone is unavailable");
  } finally { state.openingMic = false; }
}
const chatAgent = { epoch: 0, view: null, busy: false };
function showChatAgentError(message) {
  byId("chat-agent-retry").hidden = !message;
  const status = byId("chat-agent-status");
  status.hidden = !message;
  status.textContent = message || "";
}
function displayChatAgents(view, host) {
  const select = byId("chat-agent");
  const options = host
    ? [{ id: "__desktop", name: view.desktop ? "Use desktop agent · " + view.desktop : "Use desktop agent" },
       ...(Array.isArray(view.agents) ? view.agents : [])]
    : [{ id: "", name: "Just the AI" }, ...(Array.isArray(view.host) ? view.host : []),
       ...(Array.isArray(view.own) ? view.own.map(a => ({ ...a, id: "own:" + a.id })) : [])];
  const chosen = host ? view.active : view.chosen;
  const defined = options.filter(a => a && typeof a.id === "string" && typeof a.name === "string");
  select.replaceChildren(...defined.map(a => new Option(a.name, a.id)));
  if (!defined.length) select.add(new Option("No agents available", ""));
  else if (defined.some(a => a.id === chosen)) select.value = chosen;
  else { select.prepend(new Option("Choose an agent", "__choose")); select.value = "__choose"; }
  select.disabled = !defined.length;
  chatAgent.view = view;
  showChatAgentError("");
}
async function refreshChatAgents() {
  if (!state.account || chatAgent.busy) return;
  const select = byId("chat-agent"), host = state.role === "host", generation = ++chatAgent.epoch;
  chatAgent.busy = true;
  if (!chatAgent.view) select.replaceChildren(new Option("Loading agents…", ""));
  select.disabled = true;
  try {
    const view = await api(host ? "/api/canvas/agents" : "/api/me/agents");
    if (generation === chatAgent.epoch && state.account) displayChatAgents(view, host);
  } catch {
    if (generation !== chatAgent.epoch) return;
    if (!chatAgent.view) select.replaceChildren(new Option("Agents unavailable", ""));
    showChatAgentError("Couldn’t reach the agent list. Tap Retry.");
  } finally { if (generation === chatAgent.epoch) chatAgent.busy = false; }
}
async function changeChatAgent() {
  const select = byId("chat-agent"), id = select.value, before = chatAgent.view;
  if (!before || !state.account || chatAgent.busy || id === "__choose") return;
  const host = state.role === "host", generation = ++chatAgent.epoch;
  chatAgent.busy = true; select.disabled = true;
  try {
    const view = await api(host ? "/api/canvas/agents" : "/api/me/agents/use", { method:"POST", body:JSON.stringify({ agent:id }) });
    if (generation !== chatAgent.epoch) return;
    displayChatAgents(view, host);
    showToast("Agent switched for your next message.");
  } catch {
    if (generation !== chatAgent.epoch) return;
    displayChatAgents(before, host);
    showChatAgentError("Couldn’t switch agents. Your previous agent is still selected.");
  } finally { if (generation === chatAgent.epoch) chatAgent.busy = false; }
}
byId("chat-agent").addEventListener("change", changeChatAgent);
byId("chat-agent-retry").addEventListener("click", refreshChatAgents);
document.addEventListener("canvas-message", event => {
  if (event.detail?.type === "agents" && state.role === "host" && document.querySelector(".screen.active")?.dataset.screen === "chat") refreshChatAgents();
});
function selectScreen(name) {
  const previous = document.querySelector(".screen.active")?.dataset.screen;
  document.querySelectorAll(".screen").forEach((screen) => screen.classList.toggle("active", screen.dataset.screen === name));
  document.querySelectorAll(".nav-item").forEach((item) => {
    const current = item.dataset.tab === name;
    item.classList.toggle("active", current);
    if (current) item.setAttribute("aria-current", "page"); else item.removeAttribute("aria-current");
  });
  if (name !== previous) window.scrollTo(0, 0);
  if (name === "chat" && name !== previous) refreshChatAgents();
  document.dispatchEvent(new CustomEvent("screen-change", { detail: { name } }));
}

function showLogin(message = "") {
  if (nativePhoneTools && window.talkOn?.()) document.dispatchEvent(new Event("end-call"));
  cancelDictation();
  ++chatAgent.epoch; chatAgent.view = null; chatAgent.busy = false;
  state.revoked = true; state.account = null; state.role = ""; state.busy = false;
  for (const socket of [state.chat, state.telemetry, state.mobile]) { try { socket?.close(); } catch {} }
  state.chat = state.telemetry = state.mobile = null;
  byId("app").classList.remove("user-mode");
  clearInterval(state.actionsTimer); clearInterval(state.usersTimer);
  byId("app").hidden = true; byId("pairing").hidden = false;
  setAuthMode("signin");
  byId("auth-error").textContent = message;
}
function setAuthMode(mode) {
  state.authMode = mode;
  const creating = mode === "register";
  byId("show-signin").classList.toggle("selected", !creating);
  byId("show-register").classList.toggle("selected", creating);
  byId("auth-confirm-row").hidden = !creating; byId("auth-hint").hidden = !creating;
  byId("auth-confirm").required = creating;
  byId("auth-password").autocomplete = creating ? "new-password" : "current-password";
  byId("auth-submit").textContent = creating ? "Create account" : "Sign in";
  byId("auth-error").textContent = "";
}

document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => { if (button.classList.contains("active")) document.dispatchEvent(new CustomEvent("nav-again", { detail: { name: button.dataset.tab } })); selectScreen(button.dataset.tab); }));
document.querySelectorAll("[data-go]").forEach((button) => button.addEventListener("click", () => selectScreen(button.dataset.go)));
document.querySelector(".avatar").addEventListener("click", () => selectScreen("controls"));
byId("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault(); byId("auth-error").textContent = "";
  const creating = state.authMode === "register";
  const username = byId("auth-username").value.trim(); const password = byId("auth-password").value;
  if (creating && password !== byId("auth-confirm").value) { byId("auth-error").textContent = "Those passwords don't match."; return; }
  const button = byId("auth-submit"); const label = button.textContent;
  button.disabled = true; button.textContent = creating ? "Creating…" : "Signing in…";
  try {
    await api(creating ? "/api/auth/register" : "/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
    byId("auth-password").value = byId("auth-confirm").value = "";
    state.revoked = false; await connect(await api("/api/status"));
  } catch (error) { byId("auth-error").textContent = error.message; }
  finally { button.disabled = false; button.textContent = label; }
});
byId("password-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/auth/password", { method: "POST", body: JSON.stringify({ current: byId("password-current").value, new: byId("password-new").value }) });
    event.target.reset(); event.target.closest("details").open = false; showToast("Password changed.");
  } catch (error) { showToast(error.message); }
});
byId("send").addEventListener("click", () => sendPrompt());
function fitPrompt() {
  const field = byId("prompt");
  field.style.height = "auto";
  field.style.height = `${field.scrollHeight + 2}px`;
}
byId("prompt").addEventListener("input", () => { fitPrompt(); updateComposer(); });
byId("attach-quick").addEventListener("click", () => byId("option-attach").click());
byId("chat-retry").addEventListener("click", () => {
  clearTimeout(state.reconnectTimers.openChat);
  openChat().catch(() => showToast("Chat is still unavailable. Check that the host computer is running."));
});
byId("canvas-back").addEventListener("click", () => {
  document.dispatchEvent(new CustomEvent("nav-again", { detail: { name: "tools" } }));
  byId("canvas-card").hidden = true;
  document.querySelector('[data-tab="tools"]').focus({ preventScroll: true });
});
byId("prompt").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); sendPrompt(); } });
byId("load-model").addEventListener("click", switchModel);
byId("model-select").addEventListener("change", () => { byId("load-model").disabled = !state.modelOptions.has(byId("model-select").value); });
byId("thinking-select").addEventListener("change", setThinking);
byId("stop-main").addEventListener("click", stopAll); byId("stop-secondary").addEventListener("click", stopAll);
byId("cancel-chat").addEventListener("click", stopAll);
byId("refresh-users").addEventListener("click", refreshUsers);
byId("voice").addEventListener("click", () => voice("dictate"));
byId("dictation-cancel").addEventListener("click", cancelDictation);
byId("dictation-finish").addEventListener("click", finishDictation);
byId("voice-file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  const pending = state.fileVoiceMode || { mode: "dictate", generation: dictate.generation };
  event.target.value = ""; state.fileVoiceMode = null;
  if (file) sendRecording(file, file.name, pending.mode, pending.generation);
});
byId("agent-orb").addEventListener("click", () => { selectScreen("chat"); voice("dictate"); });
const pet = byId("canvas-pet"), showPet = byId("show-pet");
try { showPet.checked = localStorage.getItem("sharedCanvasPet") !== "hidden"; } catch {}
pet.hidden = !showPet.checked;
showPet.addEventListener("change", () => {
  pet.hidden = !showPet.checked;
  try { localStorage.setItem("sharedCanvasPet", showPet.checked ? "shown" : "hidden"); } catch {}
});
pet.addEventListener("click", () => {
  pet.classList.remove("wave");
  void pet.offsetWidth;
  pet.classList.add("wave");
  clearTimeout(pet.waveTimer);
  pet.waveTimer = setTimeout(() => pet.classList.remove("wave"), 720);
});
byId("show-signin").addEventListener("click", () => setAuthMode("signin"));
byId("show-register").addEventListener("click", () => setAuthMode("register"));
// Only in the Android app, which can close itself. In a browser, closing the tab does the same.
if (window.SharedCanvasPhone) {
  byId("close-app").hidden = false;
  byId("close-app").addEventListener("click", () => { if (confirm("Close Shared Canvas on this phone? It reconnects when you open it again.")) window.SharedCanvasPhone.closeApp(); });
}
byId("sign-out").addEventListener("click", async () => { try { await api("/api/auth/logout", { method: "POST" }); } finally { location.reload(); } });

api("/api/status").then((snapshot) => { state.revoked = false; return connect(snapshot); }).catch(() => { byId("pairing").hidden = false; });

// Reply tokens left count down as the reply is written; the server's own count replaces this when it finishes.
window.tokensWritten = (m) => {
  const account = state.creditsAccount;
  if (!account || !m.turn) return;
  const used = Number(account.used_tokens || 0) + Number(m.turn);
  const limit = Number(account.daily_limit || 0);
  byId("user-credits").textContent = `Reply tokens today: ${used.toLocaleString()} / ${limit.toLocaleString()} · ${Math.max(0, limit - used).toLocaleString()} remaining`;
};

// A sign-in code scanned from the laptop's screen. It's used once, and taken out of the address straight away.
(async () => {
  const code = new URLSearchParams(location.search).get("signin");
  if (!code) return;
  history.replaceState(null, "", location.pathname);
  try {
    const r = await fetch("/api/auth/qr", { method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ token: code }) });
    if (r.ok) return location.reload();
    const data = await r.json().catch(() => ({}));
    alert(data.detail || "That code didn't work. Make a new one on the laptop.");
  } catch { alert("Couldn't reach the laptop."); }
})();

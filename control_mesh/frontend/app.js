const $ = (id) => document.getElementById(id);
const tokenInput = $("token");
const authPanel = $("auth-panel");
const dashboard = $("dashboard");
const state = { token: sessionStorage.getItem("controlToken") || "", telemetry: null, chat: null, busy: false, recording: null, recorder: null };

function authHeaders(json = false) {
  return { Authorization: `Bearer ${state.token}`, ...(json ? { "Content-Type": "application/json" } : {}) };
}
function wsUrl(path, ticket) {
  const url = new URL(path, location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  url.searchParams.set("ticket", ticket);
  return url;
}
async function request(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { ...authHeaders(Boolean(options.body)), ...(options.headers || {}) } });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || `Request failed (${response.status})`);
  }
  return response.json();
}
async function ticket(role, device_id) {
  return request("/api/ws-ticket", { method: "POST", body: JSON.stringify({ role, ...(device_id ? { device_id } : {}) }) });
}
function toast(text) {
  const el = document.createElement("div"); el.className = "toast"; el.textContent = text; document.body.append(el); setTimeout(() => el.remove(), 3500);
}
function setConnected(ok) {
  const pill = $("connection"); pill.textContent = ok ? "Connected" : "Offline"; pill.classList.toggle("offline", !ok);
  $("stop").disabled = !ok;
  $("send").disabled = !ok || state.busy;
}
function addMessage(role, text) {
  const messages = $("messages");
  const empty = messages.querySelector(".empty"); if (empty) empty.remove();
  const el = document.createElement("div"); el.className = `message ${role}`; el.textContent = text; messages.append(el); messages.scrollTop = messages.scrollHeight; return el;
}

async function connect() {
  state.token = tokenInput.value.trim() || state.token;
  if (state.token.length < 32) throw new Error("Owner token must be at least 32 characters");
  state.token && sessionStorage.setItem("controlToken", state.token);
  await request("/api/status");
  authPanel.hidden = true; dashboard.hidden = false; setConnected(true);
  await loadModels();
  await connectTelemetry();
  await connectChat();
  await refreshActions();
  if (state.actionTimer) clearInterval(state.actionTimer);
  state.actionTimer = setInterval(() => { if (!document.hidden) refreshActions(); }, 2500);  // not while the page is hidden
  if (!state.watchingVisibility) { state.watchingVisibility = true; document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshActions(); }); }
}
async function loadModels() {
  const data = await request("/api/models");
  const select = $("model-select"); select.replaceChildren();
  for (const id of data.allowed_models) { const opt = document.createElement("option"); opt.value = id; opt.textContent = id; select.append(opt); }
  $("load-model").disabled = data.allowed_models.length === 0;
  $("model-label").textContent = data.loaded_model || "No model loaded";
}
async function connectTelemetry() {
  const ticketResult = await ticket("telemetry");
  const ws = new WebSocket(wsUrl("/ws/telemetry", ticketResult.ticket));
  state.telemetry = ws;
  ws.onmessage = (event) => { try { renderTelemetry(JSON.parse(event.data)); } catch {} };
  ws.onclose = () => { if (state.telemetry === ws) { setConnected(false); setTimeout(() => state.token && connectTelemetry().catch(() => {}), 1500); } };
  ws.onerror = () => ws.close();
}
async function connectChat() {
  const ticketResult = await ticket("chat");
  const ws = new WebSocket(wsUrl("/ws/chat", ticketResult.ticket));
  state.chat = ws;
  ws.onopen = () => setConnected(true);
  ws.onmessage = (event) => handleChat(JSON.parse(event.data));
  ws.onclose = () => { if (state.chat === ws) { state.chat = null; setConnected(false); setTimeout(() => state.token && connectChat().catch(() => {}), 1500); } };
  ws.onerror = () => ws.close();
}
function renderTelemetry(d) {
  $("cpu-value").textContent = `${Math.round(d.cpu_percent || 0)}%`;
  $("ram-value").textContent = `${d.ram_used_mb || 0} / ${d.ram_total_mb || 0} MB`;
  $("ram-sub").textContent = `${Math.round(d.ram_percent || 0)}% used`;
  $("speed-value").textContent = `${d.tokens_per_second || 0} tok/s`;
  $("generation-state").textContent = d.state || d.generation_state || "IDLE";
  if (d.gpu) { $("gpu-value").textContent = `${d.gpu.gpu_usage_percent}%`; $("gpu-sub").textContent = `${d.gpu.name} · ${d.gpu.vram_used_mb}/${d.gpu.vram_total_mb} MB VRAM`; }
  else { $("gpu-value").textContent = "N/A"; $("gpu-sub").textContent = "NVML unavailable"; }
  if (d.model_id) $("model-label").textContent = `${d.model_id} · ${d.quantization || "loaded"}`;
  const history = $("token-history");
  if (d.token_history?.length) { history.replaceChildren(...d.token_history.slice(-45).map((part) => { const chip = document.createElement("span"); chip.className = "token-chip"; chip.textContent = part; return chip; })); }
}
let currentReply = null;
let replyText = "";
function handleChat(message) {
  if (message.type === "generation_state") {
    state.busy = message.state === "GENERATING"; $("send").disabled = state.busy || !state.chat || state.chat.readyState !== WebSocket.OPEN;
    $("stop").disabled = !state.chat || state.chat.readyState !== WebSocket.OPEN;
  } else if (message.type === "token") {
    if (!currentReply) currentReply = addMessage("assistant", "");
    replyText += message.text; currentReply.textContent = replyText; $("messages").scrollTop = $("messages").scrollHeight;
  } else if (message.type === "done") {
    state.busy = false; $("send").disabled = !state.chat || state.chat.readyState !== WebSocket.OPEN; currentReply = null;
    if (replyText && $("speak")?.checked && "speechSynthesis" in window) { speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(replyText)); }
    replyText = "";
  } else if (message.type === "error") {
    addMessage("error", message.error || "Agent error"); state.busy = false; currentReply = null; replyText = ""; $("send").disabled = false;
  }
}
function sendPrompt(text = $("prompt").value.trim()) {
  if (!text || !state.chat || state.chat.readyState !== WebSocket.OPEN || state.busy) return;
  addMessage("user", text); $("prompt").value = ""; currentReply = null; replyText = "";
  state.chat.send(JSON.stringify({ type: "prompt", text, max_new_tokens: 512, temperature: 0.7 }));
}

async function refreshActions() {
  try {
    const { actions } = await request("/api/actions/pending");
    const root = $("actions"); root.replaceChildren();
    if (!actions.length) { const p = document.createElement("p"); p.className = "muted"; p.textContent = "No pending actions."; root.append(p); return; }
    for (const item of actions) {
      const card = document.createElement("div"); card.className = "action-card";
      const title = document.createElement("strong"); title.textContent = actionLabel(item.action); card.append(title);
      const why = document.createElement("p"); why.textContent = `${item.rationale} · target ${item.device_id}`; card.append(why);
      const actions = document.createElement("div"); actions.className = "action-actions";
      const allow = document.createElement("button"); allow.className = "allow"; allow.textContent = "Allow this action"; allow.onclick = () => decideAction(item.action_id, "approve");
      const deny = document.createElement("button"); deny.className = "deny"; deny.textContent = "Deny"; deny.onclick = () => decideAction(item.action_id, "deny");
      actions.append(allow, deny); card.append(actions); root.append(card);
    }
  } catch {}
}
function actionLabel(a) {
  if (a.kind === "launch_app") return `Launch ${a.package}`;
  if (a.kind === "tap") return `Tap at ${(a.x * 100).toFixed(0)}%, ${(a.y * 100).toFixed(0)}%`;
  if (a.kind === "scroll") return `Scroll ${a.direction}`;
  if (a.kind === "type_text") return `Type: “${a.text}”`;
  return "Device action";
}
async function decideAction(id, decision) {
  try { await request(`/api/actions/${id}/${decision}`, { method: "POST" }); toast(decision === "approve" ? "Approved; the phone may execute this action." : "Action denied."); await refreshActions(); }
  catch (e) { toast(e.message); }
}
async function loadModel() {
  const button = $("load-model"); button.disabled = true; button.textContent = "Downloading / loading…";
  try {
    const result = await request("/api/switch_model", { method: "POST", body: JSON.stringify({ model_id: $("model-select").value, quantization: $("quantization").value }) });
    $("model-label").textContent = `${result.model_id} · ${result.quantization}`; toast("Model ready.");
  } catch (e) { toast(e.message); }
  finally { button.disabled = false; button.textContent = "Load / switch model"; }
}
async function stopAll() {
  const button = $("stop"); button.disabled = true;
  try { await request("/api/stop", { method: "POST" }); toast("STOP sent. The inference worker is cancelled if it was running."); }
  catch (e) { toast(e.message); }
  finally { state.busy = false; button.disabled = !state.token; $("send").disabled = false; }
}
async function voicePrompt() {
  if (state.recording) { state.recorder.stop(); return; }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) { toast("This browser does not support audio recording."); return; }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const recorder = new MediaRecorder(stream); const chunks = []; state.recorder = recorder; state.recording = true;
    $("voice").textContent = "■ Stop recording"; $("voice-status").textContent = "Recording locally…";
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    recorder.onstop = async () => {
      stream.getTracks().forEach((track) => track.stop()); state.recording = false; state.recorder = null; $("voice").textContent = "Voice";
      try {
        $("voice-status").textContent = "Transcribing locally…";
        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" }); const form = new FormData(); form.append("file", blob, "voice.webm");
        const response = await fetch("/api/voice/transcribe", { method: "POST", headers: authHeaders(), body: form });
        const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Transcription failed");
        $("voice-status").textContent = data.text ? "Transcription ready; sending prompt." : "No speech detected.";
        if (data.text) sendPrompt(data.text);
      } catch (e) { $("voice-status").textContent = e.message; }
    };
    recorder.start();
  } catch (e) { toast(`Microphone unavailable: ${e.message}`); }
}

$("auth-form").addEventListener("submit", async (e) => { e.preventDefault(); $("auth-error").textContent = ""; try { await connect(); } catch (err) { $("auth-error").textContent = err.message; setConnected(false); } });
$("send").addEventListener("click", () => sendPrompt());
$("prompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendPrompt(); } });
$("stop").addEventListener("click", stopAll);
$("load-model").addEventListener("click", loadModel);
$("voice").addEventListener("click", voicePrompt);
if (state.token) { tokenInput.value = state.token; connect().catch((e) => { $("auth-error").textContent = e.message; sessionStorage.removeItem("controlToken"); state.token = ""; }); }

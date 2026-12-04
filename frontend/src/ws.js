import { useStore, applyPatch } from './store'

// Messages for the tool iframe are dispatched here; ToolCanvas forwards them via postMessage.
export const toolBus = new EventTarget()
const toTool = (detail) => toolBus.dispatchEvent(new CustomEvent('to-tool', { detail }))
const activeContext = (chats) => chats?.chats?.find((chat) => chat.id === chats.active)?.context_usage ?? null

let sock = null
const pendingChats = new Map()

export function connect() {
  if (sock && sock.readyState <= WebSocket.OPEN) return
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  sock = new WebSocket(`${proto}://${location.host}/ws`)
  sock.onopen = () => useStore.setState({ connected: true })
  sock.onclose = (event) => {
    useStore.setState({ connected: false })
    for (const pending of pendingChats.values()) { clearTimeout(pending.timer); pending.reject(new Error('Connection lost. Your draft has been kept.')) }
    pendingChats.clear()
    // A socket refused for not being signed in looks like any other dropped one, so ask.
    fetch('/api/auth/state').then((r) => r.json()).then((s) => { if (!s.signed_in) window.location.replace('/signin') }).catch(() => {})
    setTimeout(connect, 1000)
  }
  sock.onmessage = (e) => handle(JSON.parse(e.data))
}

export function send(msg) {
  if (sock?.readyState !== WebSocket.OPEN) return false
  try { sock.send(JSON.stringify(msg)); return true } catch { return false }
}

export function sendChat(msg) {
  if (sock?.readyState !== WebSocket.OPEN) return Promise.reject(new Error('Reconnecting. Your draft has been kept.'))
  const message_id = msg.message_id || crypto.randomUUID()
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pendingChats.delete(message_id); reject(new Error('No acceptance received. Your draft has been kept; you can retry.')) }, 30000)
    pendingChats.set(message_id, { resolve, reject, timer })
    if (!send({ ...msg, type: 'chat', message_id })) {
      clearTimeout(timer); pendingChats.delete(message_id); reject(new Error('Connection lost. Your draft has been kept.'))
    }
  })
}

const fromHistory = (h) => ({ role: h.role, text: h.display || h.content, meta: h.meta, thinking: h.thinking,
  attachments: h.attachments, ts: h.ts ? h.ts * 1000 : undefined })

const fromSnapshot = (snap) => ({
  tool: snap.tool, manifest: snap.manifest, state: snap.state, version: snap.version, locks: snap.locks,
})

// However fast a model writes, the screen updates about 15 times a second.
let pendingWords = ''
let paintTimer = null
function paintSoon() {
  if (paintTimer) return
  paintTimer = setTimeout(() => {
    paintTimer = null
    if (pendingWords) useStore.setState((s) => ({ liveText: `${s.liveText || ''}${pendingWords}` }))
    pendingWords = ''
  }, 66)
}
function clearLive() {
  clearTimeout(paintTimer)
  paintTimer = null
  pendingWords = ''
  return { liveText: '' }
}

const pushLog = (entry) => useStore.setState((s) => ({ log: [...s.log.slice(-199), entry] }))

function handle(m) {
  const s = useStore.getState()
  if (m.actor_id) return // something of a phone user's: private to them
  switch (m.type) {
    case 'chat_ack': {
      const pending = pendingChats.get(m.message_id)
      if (pending) {
        clearTimeout(pending.timer); pendingChats.delete(m.message_id)
        if (m.ok) pending.resolve(true)
        else pending.reject(new Error(m.error || 'Message was not accepted.'))
      }
      break
    }
    case 'signed_out':
      window.location.replace('/signin')
      break
    case 'save_status':
      useStore.setState({ saveError: m.error || '' })
      break
    case 'hello':
      useStore.setState({
        ...clearLive(), liveThinking: '',
        clientId: m.client_id,
        messages: m.history.map(fromHistory),
        chats: m.chats || s.chats,
        contextUsage: activeContext(m.chats || s.chats),
        prefs: m.prefs || s.prefs,
        plans: m.plans || [],
        questions: m.questions || [],
        taskPlans: m.task_plans || {},
        agent: m.agent,
        gateway: m.gateway,
        tools: m.tools,
        computerMode: m.computer.mode,
        approvals: m.approvals,
        memories: m.memories,
        agents: m.agents,
        recording: m.recording,
        settings: m.settings,
        training: m.training,
        aiButtons: m.ai_buttons || [],
        ...fromSnapshot(m.snapshot),
        toolEpoch: s.toolEpoch + 1,
      })
      break
    case 'tool_loaded':
      useStore.setState({ ...fromSnapshot(m.snapshot), toolEpoch: s.toolEpoch + 1 })
      pushLog({ stage: 'tool', detail: `loaded ${m.snapshot.tool?.name}`, ts: Date.now() / 1000 })
      break
    case 'sync':
      useStore.setState(fromSnapshot(m.snapshot))
      toTool({ type: 'apply', patch: m.snapshot.state, replace: true, source: 'sync' })
      break
    case 'patch':
      useStore.setState({ state: applyPatch(s.state, m.patch), version: m.version, locks: m.locks })
      // The originating iframe already shows its own edit (optimistic update).
      if (m.origin !== s.clientId) toTool({ type: 'apply', patch: m.patch, source: m.source })
      break
    case 'locks':
      useStore.setState({ locks: m.locks })
      break
    case 'chat':
      if (m.chat_id && m.chat_id !== s.chats.active) break // a reply for a chat that isn't open right now
      useStore.setState({
        messages: [...s.messages, { role: m.role, text: m.text, meta: m.meta, action: m.action, thinking: m.thinking,
          attachments: m.attachments, ts: Date.now() }],
        ...(m.role === 'assistant' ? { liveThinking: '' } : {}),
        ...(m.role === 'assistant' || m.role === 'system' ? clearLive() : {}),
      })
      break
    case 'chat_delta':
      if (m.chat_id && m.chat_id !== s.chats.active) break
      if (m.reset) {
        pendingWords = ''
        useStore.setState({ liveText: '' })
      } else {
        pendingWords += m.text
        paintSoon()
      }
      break
    case 'localai':
      useStore.setState((old) => ({ localai: { ...old.localai, [m.stage]: m } }))
      if (m.stage === 'runner') window.dispatchEvent(new Event('models-changed'))
      break
    case 'bugs':
      useStore.setState({ bugCount: m.open })
      break
    case 'gmail_reviews':
      useStore.setState({ gmailPending: m.pending })
      window.dispatchEvent(new Event('gmail-reviews-changed'))
      break
    case 'thinking':
      if (m.chat_id === s.chats.active) useStore.setState({ liveThinking: `${s.liveThinking}${s.liveThinking ? '\n\n' : ''}${m.text}` })
      break
    case 'chats':
      useStore.setState({ chats: m.chats, contextUsage: activeContext(m.chats),
        ...(m.history ? { messages: m.history.map(fromHistory), liveThinking: '', ...clearLive() } : {}) })
      break
    case 'context_usage':
      if (m.chat_id === s.chats.active) useStore.setState({ contextUsage: m.context_usage })
      break
    case 'context_compacted':
      if (m.chat_id === s.chats.active) window.dispatchEvent(new Event('context-compacted'))
      break
    case 'assets':
      useStore.setState({ assets: m.assets })
      break
    case 'prefs':
      useStore.setState({ prefs: m.prefs })
      break
    case 'plan_request':
      useStore.setState({ plans: [...s.plans.filter((p) => p.id !== m.id), m] })
      break
    case 'plan_resolved':
      useStore.setState({ plans: s.plans.filter((p) => p.id !== m.id) })
      break
    case 'question_request':
      useStore.setState({ questions: [...s.questions.filter((q) => q.id !== m.id), m] })
      break
    case 'question_resolved':
      useStore.setState({ questions: s.questions.filter((q) => q.id !== m.id) })
      break
    case 'task_plan': {
      const taskPlans = { ...s.taskPlans }
      if (m.plan) taskPlans[m.chat_id] = m.plan
      else delete taskPlans[m.chat_id]
      useStore.setState({ taskPlans })
      break
    }
    case 'tokens_live':
      useStore.setState({ liveTokens: { ...s.liveTokens, ...m } })
      break
    case 'commands_changed':
      window.dispatchEvent(new Event('commands-changed'))
      break
    case 'open_modal':
      useStore.setState({ modal: m.modal })
      break
    case 'open_section':
      useStore.setState({ modal: 'settings', settingsSection: m.section })
      break
    case 'train_status':
      useStore.setState({ trainJob: m.job })
      break
    case 'media_status':
      useStore.setState({ mediaStatus: m })
      break
    case 'telemetry':
      pushLog(m)
      break
    case 'agent_status':
      useStore.setState({ agent: { status: m.status, detail: m.detail }, ...(m.status === 'idle' ? { liveThinking: '', ...clearLive(), liveTokens: { ...s.liveTokens, turn: 0 } } : {}) })
      break
    case 'invoke_action':
      toTool({ type: 'action', name: m.name, args: m.args, callId: m.call_id })
      break
    case 'gateway':
      useStore.setState({ gateway: m.gateway })
      break
    case 'tools':
      useStore.setState({ tools: m.tools })
      break
    case 'computer':
      useStore.setState({ computerMode: m.mode })
      break
    case 'approval_request':
      useStore.setState({ approvals: [...s.approvals.filter((a) => a.id !== m.id), m] })
      break
    case 'memories':
      useStore.setState({ memories: m.memories })
      break
    case 'agents':
      useStore.setState({ agents: m.agents })
      break
    case 'recording':
      useStore.setState({ recording: m.recording })
      break
    case 'settings':
      useStore.setState({ settings: m.settings })
      break
    case 'training':
      useStore.setState({ training: m.training })
      break
    case 'ai_buttons':
      useStore.setState({ aiButtons: m.buttons })
      break
    case 'approval_resolved':
      useStore.setState({ approvals: s.approvals.filter((a) => a.id !== m.id) })
      break
  }
}

import { useShallow } from 'zustand/react/shallow'
import AgentFace from './AgentFace.jsx'
import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { send } from '../ws'
import ModelPicker from './ModelPicker.jsx'
import KeysButton from './KeysButton.jsx'
import Dashboard from './Dashboard.jsx'

const select = 'rounded-md border border-zinc-300 bg-white px-2 py-1 text-sm dark:border-zinc-700 dark:bg-zinc-900'
const button = 'rounded-md border border-zinc-300 px-2.5 py-1 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800'

export default function Header() {
  const { connected, tools, tool, inspectorOpen, toggleInspector, memories, openModal } = useStore(useShallow((s) => ({ connected: s.connected, tools: s.tools, tool: s.tool, inspectorOpen: s.inspectorOpen, toggleInspector: s.toggleInspector, memories: s.memories, openModal: s.openModal })))
  const current = tools.find((t) => t.id === tool?.id) || tool
  const agentMemories = memories.filter((m) => !String(m.owner || '').startsWith('user-')).length

  return (
    <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-zinc-200 px-4 py-2 dark:border-zinc-800">
      <div className="flex items-center gap-2 font-semibold">
        <img src="/icon-192.png" alt="" className="h-6 w-6" />
        Shared Canvas
      </div>
      <span
        className={`h-2 w-2 rounded-full ${connected ? 'bg-emerald-500' : 'bg-red-500 pulse-dot'}`}
        title={connected ? 'Connected' : 'Reconnecting…'}
      />
      <div className="ml-auto flex flex-wrap items-center gap-2">
        <Dashboard />
        <AgentPicker />
        <button className={button} onClick={() => openModal('memory')}>Memory{agentMemories ? ` (${agentMemories})` : ''}</button>
        <TrainButton />
                <button className={button} onClick={() => openModal('train')} title="Pick a dataset and train the model you chose under Models">🧪 Retrain</button>
        <ModelPicker />
        <KeysButton onSaved={() => window.dispatchEvent(new Event('models-changed'))} />
        <ComputerSwitch />
        <button
          className={`${button} flex items-center gap-1.5`}
          onClick={() => openModal('gallery')}
          title="Browse canvas tools (or upload your own)"
          aria-label={`Canvas tool: ${current?.name || 'none'} — open the tool gallery`}
        >
          <span className="text-base leading-none">{current?.icon || '🧩'}</span>
          <span className="max-w-[9rem] truncate">{current?.name || 'Pick a tool'}</span>
          <span className="text-zinc-400">▾</span>
        </button>
        <button className={`${button} ${inspectorOpen ? 'bg-zinc-100 dark:bg-zinc-800' : ''}`} onClick={toggleInspector}>
          State
        </button>
        <GmailButton connected={connected} />
        <button className={button} onClick={() => openModal('settings')} title="Settings" aria-label="Settings">⚙</button>
        <button className={`${button} text-red-600`} title="Close Shared Canvas completely: the AI, voice keys and your phone's connection stop" onClick={async () => {
          if (!window.confirm('Close Shared Canvas? Everything stops until you open it again. You stay signed in.')) return
          await fetch('/api/app/close', { method: 'POST' }).catch(() => {})
          if (window.pywebview?.api?.close_now) window.pywebview.api.close_now(); else window.close()
        }}>Close app</button>
      </div>
    </header>
  )
}

function GmailButton({ connected }) {
  const count = useStore((s) => s.gmailPending)
  useEffect(() => {
    if (!connected) return
    let current = true
    fetch('/api/gmail/reviews/count', { cache: 'no-store' })
      .then((response) => response.ok ? response.json() : null)
      .then((result) => { if (current && result) useStore.setState({ gmailPending: result.pending }) })
      .catch(() => {})
    return () => { current = false }
  }, [connected])
  return <button type="button" className={button} onClick={() => useStore.getState().openGmail()}>
    Gmail <span aria-live="polite" className="font-medium text-accent">{count > 0 ? `· ${count} to review` : ''}</span>
  </button>
}

// Train mode: the active agent watches what you do and turns each task into a lesson in its memory.
function TrainButton() {
  const training = useStore((s) => s.training)
  const [error, setError] = useState(null)
  async function toggle() {
    setError(null)
    const r = await fetch(`/api/training/${training?.on ? 'stop' : 'start'}`, { method: 'POST' })
    if (!r.ok) setError((await r.json()).detail)
  }
  return (
    <button
      className={`${button} ${training?.on ? 'border-red-500 bg-red-600 text-white hover:bg-red-700' : ''}`}
      onClick={toggle}
      title={error || (training?.on ? 'Stop training' : 'Train the active agent: just use your computer and it learns from watching you')}
    >
      {training?.on ? '■ Stop training' : '🎓 Train'}
    </button>
  )
}

// Buttons the local AI added for you (kept in its own ai_space folder).
export function AIButtonsBar() {
  const { aiButtons, tools } = useStore(useShallow((s) => ({ aiButtons: s.aiButtons, tools: s.tools })))
  const [folded, setFolded] = useState(() => { try { return localStorage.getItem('cw.aiBarFolded') === '1' } catch { return false } })
  if (!aiButtons?.length) return null
  function fold(next) {
    setFolded(next)
    try { localStorage.setItem('cw.aiBarFolded', next ? '1' : '0') } catch { /* it just won't be remembered */ }
  }
  function remove(b) {
    if (window.confirm(`Delete the button “${b.label}”?`)) fetch(`/api/ai_space/buttons/${encodeURIComponent(b.id)}`, { method: 'DELETE' })
  }
  function press(b) {
    if (b.tool) {
      const t = tools.find((x) => x.id === b.tool || x.name.toLowerCase() === b.tool.toLowerCase())
      if (t) return send({ type: 'load_tool', tool_id: t.id })
    }
    if (b.prompt) send({ type: 'chat', text: b.agent ? `${b.agent}, ${b.prompt}` : b.prompt })
  }
  return (
    <div className="flex flex-wrap items-center gap-1.5 border-b border-zinc-200 px-4 py-1.5 dark:border-zinc-800">
      <button onClick={() => fold(!folded)} aria-expanded={!folded} title={folded ? 'Show the buttons your AI made' : 'Hide these'}
        className="text-[10px] font-semibold uppercase tracking-wide text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-200">
        {folded ? '▸' : '▾'} ✨ AI{folded ? ` (${aiButtons.length})` : ''}
      </button>
      {!folded && aiButtons.map((b) => (
        <span key={b.id} className="inline-flex items-center rounded-full border border-dashed border-accent/60 text-xs">
          <button onClick={() => press(b)} title={b.prompt || `Open ${b.tool}`} className="rounded-l-full py-0.5 pl-2.5 pr-1 hover:bg-accent/10">{b.icon} {b.label}</button>
          <button onClick={() => remove(b)} aria-label={`Delete ${b.label}`} title="Delete this button" className="rounded-r-full py-0.5 pl-1 pr-2 text-zinc-400 hover:text-red-600">✕</button>
        </span>
      ))}
    </div>
  )
}

function AgentPicker() {
  const { agents, openModal } = useStore(useShallow((s) => ({ agents: s.agents, openModal: s.openModal })))
  const active = agents.agents.find((a) => a.id === agents.active)
  return (
    <div className="flex items-center gap-1.5">
      <AgentFace agent={active} size={active?.picture ? 20 : 12} />
      <select
        aria-label="Active agent"
        className={select}
        value={agents.active || ''}
        onChange={(e) => fetch(`/api/agents/${e.target.value}/activate`, { method: 'POST' })}
      >
        {agents.agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
      </select>
      <button className={button} onClick={() => openModal('agents')}>Agents</button>
    </div>
  )
}

const COMPUTER_MODES = {
  off: 'Off',
  look: 'Look only — sees the screen, touches nothing',
  ask: 'On — ask before each action',
  auto: 'On — asks only for important things',
}

function ComputerSwitch() {
  const mode = useStore((s) => s.computerMode)
  const [error, setError] = useState(null)

  async function change(next) {
    setError(null)
    const r = await fetch('/api/computer', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: next }),
    })
    if (!r.ok) setError((await r.json()).detail)
  }

  const tone = mode === 'off' ? '' : mode === 'look' ? 'border-sky-400 text-sky-700 dark:text-sky-300' : mode === 'ask'
    ? 'border-amber-400 text-amber-700 dark:text-amber-300'
    : 'border-red-500 text-red-600 dark:text-red-400'
  return (
    <div className="flex items-center gap-1.5">
      <label className="text-xs text-zinc-500" htmlFor="computer-mode">Computer control</label>
      <select
        id="computer-mode"
        className={`${select} ${tone}`}
        value={mode}
        onChange={(e) => change(e.target.value)}
        title="Lets the agent take screenshots and use your mouse and keyboard. At every level it stops and asks before running a command, spending money, typing a password, or sending or deleting something. Emergency stop: move your mouse into the top-left corner of the screen."
      >
        {Object.entries(COMPUTER_MODES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select>
      {error && <span className="text-xs text-red-600" title={error}>unavailable</span>}
    </div>
  )
}

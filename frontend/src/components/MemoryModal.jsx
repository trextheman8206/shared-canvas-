import { useShallow } from 'zustand/react/shallow'
import { useState } from 'react'
import { useStore } from '../store'
import Modal, { btn, input, primary } from './Modal.jsx'

const STATUS = { recording: 'watching…', raw: 'saved, not summarized yet', summarizing: 'learning…', ready: null }
const ownerOf = (name) => (name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'shared'

export default function MemoryModal() {
  const { memories, agents, openModal } = useStore(useShallow((s) => ({ memories: s.memories, agents: s.agents, openModal: s.openModal })))
  const tabs = [...agents.agents.map((a) => ({ owner: ownerOf(a.name), label: a.name, color: a.color })),
                { owner: 'shared', label: 'Shared', color: '#888' }]
  const activeName = agents.agents.find((a) => a.id === agents.active)?.name
  const [tab, setTab] = useState(ownerOf(activeName) || 'shared')
  const [open, setOpen] = useState(null)
  const [note, setNote] = useState('')
  const [error, setError] = useState(null)
  const [search, setSearch] = useState('')
  const words = search.toLowerCase().split(/\s+/).filter(Boolean)
  const matches = (m) => {
    const text = [m.title, m.summary, m.applies_to, m.when_to_use, ...(m.steps || []), ...(m.raw_steps || []), ...(m.tags || [])].join(' ').toLowerCase()
    return words.every((w) => text.includes(w))
  }
  // A search looks through everyone's, since you might not remember which agent learned it.
  const list = memories.filter((m) => (words.length ? matches(m) : m.owner === tab))
  const nameOf = (owner) => tabs.find((t) => t.owner === owner)?.label || owner
  const tabLabel = tabs.find((t) => t.owner === tab)?.label || tab

  async function addNote(e) {
    e.preventDefault()
    if (!note.trim()) return
    setError(null)
    const r = await fetch(`/api/memories/${tab}/note`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: note }),
    })
    if (!r.ok) return setError((await r.json()).detail)
    setNote('')
  }

  async function showNow() {
    setError(null)
    const r = await fetch('/api/record/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'demo' }),
    })
    if (!r.ok) return setError((await r.json()).detail)
    openModal(null)
  }

  return (
    <Modal title="Memory" onClose={() => openModal(null)} wide>
      <p className="mb-4 text-sm text-zinc-500">
        Each agent has its own memory: lessons you showed it (by taking over, or with 🎓 Train) and things it was
        told to remember. Nothing but text is kept — no screenshots or videos.
      </p>
      <div className="mb-3 flex flex-wrap gap-1 border-b border-zinc-200 dark:border-zinc-800">
        {tabs.map((t) => (
          <button key={t.owner} onClick={() => { setTab(t.owner); setOpen(null) }}
            className={`-mb-px flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm ${tab === t.owner ? 'border-accent font-medium text-accent' : 'border-transparent text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200'}`}>
            <span className="h-2 w-2 rounded-full" style={{ background: t.color }} />
            {t.label} <span className="text-xs text-zinc-400">{memories.filter((m) => m.owner === t.owner).length}</span>
          </button>
        ))}
      </div>

      <input className={`${input} mb-2`} type="search" aria-label="Search everything your agents have learned" placeholder="Search everything your agents have learned" value={search} onChange={(e) => setSearch(e.target.value)} />
      {words.length > 0 && <p className="mb-2 text-xs text-zinc-500">{list.length} found, across all agents</p>}
      <form onSubmit={addNote} className="mb-4 flex flex-wrap gap-2">
        <input className={`${input} min-w-56 flex-1`} value={note} onChange={(e) => setNote(e.target.value)}
          placeholder={`Tell ${tabLabel} something to remember, e.g. “My favourite show is Cyberpunk: Edgerunners”`} />
        <button className={primary}>Remember</button>
        <button type="button" className={btn} onClick={showNow} title="Do a task yourself now; the active agent watches and learns it">● Show it now</button>
      </form>
      {error && <div className="mb-3 text-sm text-red-600">{error}</div>}
      <p className="mb-3 text-xs text-zinc-500">Saved in <code>backend/data/memories/{tab}/</code>.</p>

      {list.length === 0 && <div className="py-8 text-center text-sm text-zinc-400">Nothing here yet.</div>}
      <div className="space-y-2">
        {list.map((m) => (
          <div key={m.id} className="rounded-lg border border-zinc-200 dark:border-zinc-800">
            <button className="flex w-full items-center gap-3 p-3 text-left" onClick={() => setOpen(open === m.id ? null : m.id)}>
              <span className="text-lg">{m.kind === 'note' ? '📝' : '🎓'}</span>
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{m.summary || m.title}</div>
                <div className="truncate text-xs text-zinc-500">
                  {words.length > 0 && `${nameOf(m.owner)} · `}{m.kind === 'note' ? 'note' : (m.applies_to || `${(m.steps?.length || m.raw_steps?.length || 0)} steps`)} · {m.created}{m.locked ? ' · locked' : ''}
                </div>
              </div>
              {STATUS[m.status] && <span className="shrink-0 rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-800 dark:bg-amber-950 dark:text-amber-300">{STATUS[m.status]}</span>}
            </button>
            {open === m.id && (
              <div className="border-t border-zinc-200 p-3 text-sm dark:border-zinc-800">
                {m.when_to_use && <p className="mb-2 text-zinc-600 dark:text-zinc-300">{m.when_to_use}</p>}
                {m.kind !== 'note' && (
                  <ol className="mb-3 list-decimal space-y-1 pl-5">
                    {(m.steps?.length ? m.steps : m.raw_steps || []).map((s, i) => <li key={i}>{s}</li>)}
                  </ol>
                )}
                {m.steps?.length > 0 && m.raw_steps?.length > 0 && (
                  <details className="mb-3 text-xs text-zinc-500">
                    <summary className="cursor-pointer">What it actually saw you do ({m.raw_steps.length})</summary>
                    <ol className="mt-1 list-decimal pl-5">{m.raw_steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
                  </details>
                )}
                <div className="flex gap-2">
                  {m.kind !== 'note' && <button className={btn} onClick={() => fetch(`/api/memories/${m.owner}/${m.id}/relearn`, { method: 'POST' })}>Re-learn</button>}
                  {!m.locked && <button className={`${btn} text-red-600`} onClick={() => { fetch(`/api/memories/${m.owner}/${m.id}`, { method: 'DELETE' }); setOpen(null) }}>Delete (to Recycle Bin)</button>}
                </div>
              </div>
            )}
          </div>
        ))}
      </div>
    </Modal>
  )
}

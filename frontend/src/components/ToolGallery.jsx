import { useShallow } from 'zustand/react/shallow'
import { useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { send } from '../ws'
import Modal, { input } from './Modal.jsx'
import ToolCollective, { Badge } from './ToolCollective.jsx'

const card = 'group flex flex-col gap-1.5 rounded-xl border p-4 text-left transition hover:-translate-y-0.5 hover:shadow-md'
const chip = (on) => `rounded-full border px-3 py-1 text-xs ${on ? 'border-accent bg-accent text-white' : 'border-zinc-300 hover:border-accent dark:border-zinc-700'}`
const VIEWS = [['all', 'All'], ['grouped', 'Organized'], ['html', 'HTML'], ['mcp', 'MCP'], ['api', 'API'], ['fav', '★ Favorites']]
const SORTS = [['default', 'Usual order'], ['az', 'A to Z'], ['za', 'Z to A']]
const GROUPS = [['html', 'HTML tools'], ['mcp', 'MCP servers and apps'], ['api', 'APIs']]

const remember = (key, fallback) => { try { return localStorage.getItem(key) || fallback } catch { return fallback } }
const keep = (key, value) => { try { localStorage.setItem(key, value) } catch { /* private window: just not remembered */ } }

export default function ToolGallery() {
  const { tools, tool, openModal, settings } = useStore(useShallow((s) => ({ tools: s.tools, tool: s.tool, openModal: s.openModal, settings: s.settings })))
  const closeModal = () => openModal(null)
  const [query, setQuery] = useState('')
  const [view, setView] = useState(() => remember('tools.view', 'all'))
  const [sort, setSort] = useState(() => remember('tools.sort', 'default'))
  const [showRemoved, setShowRemoved] = useState(false)
  const [others, setOthers] = useState([])
  const [uploadError, setUploadError] = useState(null)
  const fileInput = useRef(null)
  const favorites = settings?.favorite_tools || []
  const hidden = settings?.hidden_tools || []

  const loadOthers = () => fetch('/api/me/collective').then((r) => r.json()).then((d) => setOthers((d.items || []).filter((i) => i.kind !== 'html' && !i.id.startsWith('html:') && !i.owner))).catch(() => {})
  useEffect(() => { loadOthers() }, [])

  const saveSetting = async (changes) => {
    const r = await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes) })
    if (r.ok) useStore.setState((s) => ({ settings: { ...s.settings, ...changes } }))
  }
  const toggleFavorite = (key) => saveSetting({ favorite_tools: favorites.includes(key) ? favorites.filter((k) => k !== key) : [...favorites, key] })

  function open(id) {
    if (id !== tool?.id) send({ type: 'load_tool', tool_id: id })
    closeModal()
  }

  // One list: canvas tools (some are whole apps, like Blender), plus the MCP servers and APIs that aren't.
  const items = [
    ...tools.map((t) => ({ key: `html:${t.id}`, kind: t.kind || 'html', name: t.name, icon: t.icon || '🧩', description: t.description || 'A custom canvas tool.', tool: t,
      opens: t.id, builtin: !!t.builtin, ai: !!t.ai })),
    ...others.filter((o) => !(o.kind === 'mcp' && tools.some((t) => t.id === `sample-${o.name.toLowerCase()}`))).map((o) => ({ key: o.id, kind: o.kind, name: o.name, icon: o.icon, description: o.description, server: o,
      opens: o.kind === 'mcp' && tools.some((t) => t.id === `sample-${o.name.toLowerCase()}`) ? `sample-${o.name.toLowerCase()}` : null })),
  ]
  const q = query.trim().toLowerCase()
  const matches = (i) => !q || `${i.name} ${i.description}`.toLowerCase().includes(q)
  let shown = items.filter((i) => matches(i) && (showRemoved ? hidden.includes(i.key) : !hidden.includes(i.key)))
  if (['html', 'mcp', 'api'].includes(view)) shown = shown.filter((i) => i.kind === view)
  if (view === 'fav') shown = shown.filter((i) => favorites.includes(i.key))
  if (sort !== 'default') shown = [...shown].sort((a, b) => a.name.localeCompare(b.name) * (sort === 'az' ? 1 : -1))

  async function remove(item) {
    if (item.builtin) return saveSetting({ hidden_tools: [...hidden, item.key] }) // built-in: taken off the list, and can come back
    if (!window.confirm(`Remove ${item.name}? ${item.kind === 'html' ? 'The tool is deleted.' : 'The AI can no longer use it.'}`)) return
    const path = item.kind === 'api' ? `apis/${item.server.ref}` : item.server ? `mcp/${encodeURIComponent(item.server.ref)}` : `tools/${item.tool.id}`
    const r = await fetch(`/api/me/${path}`, { method: 'DELETE' })
    if (!r.ok) window.alert((await r.json().catch(() => ({}))).detail || 'Couldn\'t remove it.')
    loadOthers()
  }
  const bringBack = (item) => saveSetting({ hidden_tools: hidden.filter((k) => k !== item.key) })

  async function upload(e) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setUploadError(null)
    const body = new FormData()
    body.append('file', file)
    const r = await fetch('/api/tools', { method: 'POST', body })
    if (!r.ok) return setUploadError((await r.json()).detail || `HTTP ${r.status}`)
    open((await r.json()).id)
  }

  const grid = (list) => <Grid items={list} current={tool?.id} onOpen={open} favorites={favorites} onStar={toggleFavorite} onRemove={remove} onBack={showRemoved ? bringBack : null} />
  const removedCount = items.filter((i) => hidden.includes(i.key)).length

  return (
    <Modal title="Tools" onClose={closeModal} wide>
      <input className={`${input} mb-3`} placeholder="Search tools…" value={query} onChange={(e) => setQuery(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && shown[0]?.opens && open(shown[0].opens)} autoFocus aria-label="Search tools" />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {VIEWS.map(([id, label]) => (
          <button key={id} type="button" aria-pressed={view === id} className={chip(view === id)} onClick={() => { setView(id); keep('tools.view', id) }}>{label}</button>
        ))}
        <select aria-label="Sort" className="ml-auto rounded-md border border-zinc-300 bg-transparent px-2 py-1 text-xs dark:border-zinc-700" value={sort}
          onChange={(e) => { setSort(e.target.value); keep('tools.sort', e.target.value) }}>
          {SORTS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </div>
      <p className="mb-3 text-xs text-zinc-500">
        Every tool works for you and the AI. You can also just ask in chat, e.g. “open the planner”.
        {removedCount > 0 && <button type="button" className="ml-2 text-accent underline" onClick={() => setShowRemoved((v) => !v)}>{showRemoved ? 'Back to the list' : `Show removed (${removedCount})`}</button>}
      </p>

      {view === 'grouped' ? GROUPS.map(([kind, title]) => {
        const list = shown.filter((i) => i.kind === kind)
        return list.length ? (
          <div key={kind} className="mb-5">
            <h3 className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-zinc-500"><Badge kind={kind} /> {title}</h3>
            {grid(list)}
          </div>
        ) : null
      }) : grid(shown)}

      {!shown.length && <div className="py-6 text-center text-sm text-zinc-500">{view === 'fav' && !q ? 'No favorites yet. Tap the ☆ on a tool to add it here.' : q ? `Nothing matches “${query}”.` : 'Nothing here yet.'}</div>}

      <div className="mt-5">
        <button className={`${card} w-full items-center border-dashed border-zinc-300 text-zinc-500 hover:border-accent hover:text-accent dark:border-zinc-700 sm:flex-row sm:gap-3`}
          onClick={() => fileInput.current?.click()}>
          <span className="text-2xl">＋</span>
          <span className="text-sm"><b>Upload your own tool</b> — a single .html file. Call <code>CW.ready(manifest, state)</code> so the AI can use it too.</span>
        </button>
        <input ref={fileInput} type="file" accept=".html,.htm,text/html" hidden onChange={upload} />
        {uploadError && <div className="mt-2 text-xs text-red-600">Upload failed: {uploadError}</div>}
      </div>
      <ToolCollective query={q} />
    </Modal>
  )
}

function Grid({ items, current, onOpen, favorites, onStar, onRemove, onBack }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {items.map((i) => {
        const active = i.opens && i.opens === current
        const starred = favorites.includes(i.key)
        return (
          <div key={i.key} className={`${card} relative ${active ? 'border-accent bg-accent/5 ring-1 ring-accent' : 'border-zinc-200 hover:border-zinc-300 dark:border-zinc-800 dark:hover:border-zinc-700'}`}>
            <button type="button" onClick={() => onStar(i.key)} aria-pressed={starred} aria-label={`${starred ? 'Unfavorite' : 'Favorite'} ${i.name}`}
              title={starred ? 'Take it out of your favorites' : 'Add to your favorites'}
              className={`absolute right-2 top-2 rounded px-1.5 text-lg leading-none ${starred ? 'text-amber-400' : 'text-zinc-400 hover:text-amber-400'}`}>{starred ? '★' : '☆'}</button>
            <button type="button" disabled={!i.opens} onClick={() => i.opens && onOpen(i.opens)} className="flex flex-col gap-1.5 pr-6 text-left disabled:cursor-default">
              <div className="flex items-center gap-2">
                <span className="text-2xl leading-none">{i.icon || '🧩'}</span>
                <span className="font-medium">{i.name}</span>
                {active && <span className="rounded-full bg-accent px-2 py-0.5 text-[10px] font-semibold text-white">OPEN</span>}
              </div>
              <Badge kind={i.kind} />
              <span className="text-xs leading-snug text-zinc-500">{i.description}</span>
            </button>
            <div className="mt-auto flex flex-wrap items-center gap-1.5 pt-1 text-xs">
              {i.opens && <button type="button" onClick={() => onOpen(i.opens)} className="rounded-md bg-accent px-2.5 py-1 font-medium text-white">Open</button>}
              {!i.opens && i.kind !== 'html' && <span className="text-zinc-500">{i.kind === 'api' ? 'The AI uses it for you' : 'Tools for the AI, no screen of its own'}</span>}
              {i.kind === 'html' && i.tool && <a href={`/api/me/tools/${encodeURIComponent(i.tool.id)}/download`} download title="Download this tool, to send to someone else who has Shared Canvas"
                className="rounded-md border border-zinc-300 px-2 py-1 text-zinc-600 hover:text-accent dark:border-zinc-700 dark:text-zinc-300">⬇ Download</a>}
              {onBack ? <button type="button" onClick={() => onBack(i)} className="ml-auto rounded-md border border-zinc-300 px-2 py-1 dark:border-zinc-700">Bring back</button>
                : <button type="button" onClick={() => onRemove(i)} className="ml-auto rounded-md border border-zinc-300 px-2 py-1 text-red-600 dark:border-zinc-700">Remove</button>}
            </div>
          </div>
        )
      })}
    </div>
  )
}

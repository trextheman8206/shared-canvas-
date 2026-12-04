import { useShallow } from 'zustand/react/shallow'
import { useEffect, useState } from 'react'
import { useStore } from '../store'
import Modal, { btn, input, primary } from './Modal.jsx'
import AgentFace from './AgentFace.jsx'

const BLANK = { name: '', role: '', personality: '', instructions: '', blocked_tools: [], color: '#6d5efc', computer: true, memory: true, model: null }
const TOOL_SWITCHES = [
  ['web', 'Search the internet', 'Look things up and read web pages'],
  ['making', 'Make things', 'Pictures, video, voice and edited media'],
  ['files', 'Your files', 'Find, read and share your files'],
  ['canvas', 'Canvas tools', 'Open tools and add to them'],
  ['apps', 'Apps', 'Blender, Godot, Obsidian and connected servers'],
  ['apis', 'Your APIs', 'Outside services you connected'],
  ['notes', 'Voice notes', 'Search what was said in your notes'],
  ['memory', 'Remembering', 'Save things to remember later'],
  ['devices', 'Your other devices', 'Use your phone and other devices'],
]
const COLORS = ['#6d5efc', '#10b981', '#f59e0b', '#ef4444', '#06b6d4', '#ec4899', '#84cc16', '#64748b']
const PERSONALITY_IDEAS = [
  'Calm, precise and upbeat. Short sentences.',
  'Playful and witty, but never sloppy.',
  'Patient teacher who explains every step simply.',
  'Blunt and efficient. No small talk.',
]

export default function AgentsModal() {
  const { agents, openModal } = useStore(useShallow((s) => ({ agents: s.agents, openModal: s.openModal })))
  const [editing, setEditing] = useState(null) // agent object being edited (or BLANK for new)
  const [models, setModels] = useState([])
  const [error, setError] = useState(null)
  const [picture, setPicture] = useState(null) // a new one chosen, not saved yet: { file, url }

  useEffect(() => { fetch('/api/models').then((r) => r.json()).then(setModels) }, [])

  async function activate(id) {
    await fetch(`/api/agents/${id}/activate`, { method: 'POST' })
  }

  async function save() {
    setError(null)
    const r = await fetch('/api/agents', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(editing),
    })
    if (!r.ok) return setError((await r.json()).detail)
    const saved = await r.json()
    if (picture) {
      const body = new FormData()
      body.append('file', picture.file)
      const up = await fetch(`/api/agents/${saved.id}/picture`, { method: 'POST', body })
      if (!up.ok) { setEditing({ ...editing, id: saved.id }); return setError((await up.json()).detail) }
      setPicture(null)
    }
    setEditing(null)
    if (!editing.id) activate(saved.id)
  }

  async function remove(id) {
    const r = await fetch(`/api/agents/${id}`, { method: 'DELETE' })
    if (!r.ok) setError((await r.json()).detail)
    setEditing(null)
  }

  async function importFile(e) {
    const file = e.target.files[0]
    e.target.value = ''
    if (!file) return
    setError(null)
    let data
    try { data = JSON.parse(await file.text()) } catch { return setError(`${file.name} is not a valid agent file`) }
    const { id, ...agent } = data // always import as a new agent
    const r = await fetch('/api/agents', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(agent),
    })
    if (!r.ok) return setError((await r.json()).detail)
    activate((await r.json()).id)
  }

  const modelValue =editing?.model ? `${editing.model.provider}::${editing.model.model}` : ''
  function pickModel(v) {
    if (!v) return setEditing({ ...editing, model: null })
    const cut = v.indexOf('::')  // only the first one: some model names have :: in them too
    const provider = v.slice(0, cut), model = v.slice(cut + 2)
    const entry = models.find((g) => g.provider === provider)?.models.find((m) => m.id === model)
    setEditing({ ...editing, model: { provider, model, vision: entry?.vision ?? null, tools: entry?.tools ?? null } })
  }

  return (
    <Modal title="Agents" onClose={() => openModal(null)} wide>
      {!editing ? (
        <>
          <p className="mb-4 text-sm text-zinc-500">
            Each agent has its own role, personality, model and permissions. The active agent answers in the chat.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            {agents.agents.map((a) => (
              <div key={a.id} className={`rounded-lg border p-4 ${a.id === agents.active ? 'border-accent ring-1 ring-accent' : 'border-zinc-200 dark:border-zinc-800'}`}>
                <div className="flex items-center gap-2">
                  <AgentFace agent={a} />
                  <div className="min-w-0 flex-1">
                    <div className="font-semibold">{a.name}</div>
                    <div className="truncate text-xs text-zinc-500">{a.model ? a.model.model : 'uses the selected model'}</div>
                  </div>
                  {a.id === agents.active && <span className="rounded bg-accent/15 px-2 py-0.5 text-xs font-medium text-accent">active</span>}
                </div>
                <div className="mt-3 text-sm"><span className="text-zinc-500">Job: </span>{a.role || '—'}</div>
                <div className="mt-1 text-sm"><span className="text-zinc-500">Personality: </span>{a.personality || '—'}</div>
                <div className="mt-2 flex flex-wrap gap-1 text-[11px]">
                  <span className={`rounded px-1.5 py-0.5 ${a.computer ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300' : 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800'}`}>
                    {a.computer ? 'can use the computer' : 'chat & canvas only'}
                  </span>
                  <span className={`rounded px-1.5 py-0.5 ${a.memory ? 'bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-300' : 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800'}`}>
                    {a.memory ? 'uses visual memory' : 'no memory'}
                  </span>
                </div>
                <div className="mt-3 flex gap-2">
                  {a.id !== agents.active && <button className={primary} onClick={() => activate(a.id)}>Use</button>}
                  <button className={btn} onClick={() => setEditing({ ...a })}>Edit</button>
                </div>
              </div>
            ))}
            <button onClick={() => setEditing({ ...BLANK })}
              className="flex min-h-40 items-center justify-center rounded-lg border-2 border-dashed border-zinc-300 text-sm text-zinc-500 hover:border-accent hover:text-accent dark:border-zinc-700">
              + New agent
            </button>
          </div>
          <div className="mt-4 flex items-center gap-3">
            <label className={`${btn} cursor-pointer`}>
              Import agent file…
              <input type="file" accept=".json,application/json" className="hidden" onChange={importFile} />
            </label>
            {error && <span className="text-sm text-red-600">{error}</span>}
          </div>
        </>
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            {picture ? <img src={picture.url} alt="" className="h-16 w-16 rounded-full object-cover" /> : <AgentFace agent={editing} size={64} />}
            <label className={`${btn} cursor-pointer`}>
              Upload a picture
              <input type="file" accept="image/*" className="sr-only" aria-label="Upload a picture for this agent"
                onChange={(e) => { const file = e.target.files[0]; e.target.value = ''; if (file) setPicture({ file, url: URL.createObjectURL(file) }) }} />
            </label>
            {(picture || editing.picture > 0) && (
              <button className={btn} onClick={async () => {
                if (picture) return setPicture(null)
                await fetch(`/api/agents/${editing.id}/picture`, { method: 'DELETE' })
                setEditing({ ...editing, picture: 0 })
              }}>Remove picture</button>
            )}
          </div>
          <label className="block text-sm font-medium">Name
            <input className={`${input} mt-1`} value={editing.name} maxLength={40} placeholder="e.g. Scout"
              onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
          </label>
          <label className="block text-sm font-medium">Role / job
            <textarea className={`${input} mt-1 min-h-20`} value={editing.role} maxLength={400}
              placeholder="What is this agent for? e.g. Keeps my Downloads folder tidy and renames screenshots by date."
              onChange={(e) => setEditing({ ...editing, role: e.target.value })} />
          </label>
          <label className="block text-sm font-medium">Personality
            <textarea className={`${input} mt-1 min-h-20`} value={editing.personality} maxLength={400}
              placeholder="How should it talk? e.g. Cheerful, uses short sentences, celebrates small wins."
              onChange={(e) => setEditing({ ...editing, personality: e.target.value })} />
          </label>
          <div className="flex flex-wrap gap-1.5">
            {PERSONALITY_IDEAS.map((p) => (
              <button key={p} className="rounded-full border border-zinc-300 px-2.5 py-1 text-xs hover:border-accent dark:border-zinc-700"
                onClick={() => setEditing({ ...editing, personality: p })}>{p}</button>
            ))}
          </div>
          <label className="block text-sm font-medium">Standing instructions
            <textarea className={`${input} mt-1 min-h-20`} value={editing.instructions || ''} maxLength={2000}
              placeholder="Rules it always follows. e.g. Always reply in Tagalog. Save everything in my Projects folder."
              onChange={(e) => setEditing({ ...editing, instructions: e.target.value })} />
          </label>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="text-sm font-medium">Color
              <div className="mt-1 flex gap-1.5">
                {COLORS.map((c) => (
                  <button key={c} onClick={() => setEditing({ ...editing, color: c })} aria-label={c}
                    className={`h-7 w-7 rounded-full ${editing.color === c ? 'ring-2 ring-offset-2 ring-accent dark:ring-offset-zinc-900' : ''}`} style={{ background: c }} />
                ))}
              </div>
            </div>
            <label className="block text-sm font-medium">Model
              <select className={`${input} mt-1`} value={modelValue} onChange={(e) => pickModel(e.target.value)}>
                <option value="">Use whatever model is selected</option>
                {models.filter((g) => g.reachable).map((g) => (
                  <optgroup key={g.provider} label={g.label}>
                    {g.models.map((m) => <option key={m.id} value={`${g.provider}::${m.id}`}>{m.id}{m.vision ? ' · vision' : ''}</option>)}
                  </optgroup>
                ))}
              </select>
            </label>
          </div>
          <div className="flex flex-wrap gap-5 text-sm">
            <label className="flex items-center gap-2"><input type="checkbox" checked={editing.computer}
              onChange={(e) => setEditing({ ...editing, computer: e.target.checked })} /> May use the computer & files</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={editing.memory}
              onChange={(e) => setEditing({ ...editing, memory: e.target.checked })} /> Uses visual memory</label>
          </div>
          <fieldset>
            <legend className="mb-1 text-sm font-medium">Tools it may use</legend>
            <div className="grid gap-1.5 sm:grid-cols-2">
              {TOOL_SWITCHES.map(([id, label, about]) => {
                const blocked = (editing.blocked_tools || []).includes(id)
                return (
                  <label key={id} className="flex items-start gap-2 rounded-lg border border-zinc-200 p-2 text-sm dark:border-zinc-800">
                    <input type="checkbox" className="mt-0.5" checked={!blocked}
                      onChange={() => setEditing({ ...editing, blocked_tools: blocked ? editing.blocked_tools.filter((g) => g !== id) : [...(editing.blocked_tools || []), id] })} />
                    <span>{label}<span className="block text-xs text-zinc-500">{about}</span></span>
                  </label>
                )
              })}
            </div>
          </fieldset>
          {error && <div className="text-sm text-red-600">{error}</div>}
          <div className="flex items-center gap-2 border-t border-zinc-200 pt-4 dark:border-zinc-800">
            <button className={primary} onClick={save} disabled={!editing.name.trim()}>{editing.id ? 'Save' : 'Create agent'}</button>
            <button className={btn} onClick={() => { setEditing(null); setError(null); setPicture(null) }}>Cancel</button>
            {editing.id && !editing.locked && <button className={`${btn} ml-auto text-red-600`} onClick={() => remove(editing.id)}>Delete agent</button>}
            {editing.locked && <span className="ml-auto text-xs text-zinc-500">Came with the app, so it can't be deleted</span>}
          </div>
        </div>
      )}
    </Modal>
  )
}

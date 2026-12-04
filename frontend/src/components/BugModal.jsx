import { useEffect, useState } from 'react'
import { useStore } from '../store'
import Modal, { btn, input, primary } from './Modal.jsx'
import { loadBugs, recentErrors } from '../bugs'

const LABELS = { new: 'New', fixing: 'AI is working on it', fixed: 'Fixed', wontfix: "Won't fix" }

export default function BugModal() {
  const openModal = useStore((s) => s.openModal)
  const tool = useStore((s) => s.tool)
  const count = useStore((s) => s.bugCount)
  const [bugs, setBugs] = useState([])
  const [text, setText] = useState('')
  const [note, setNote] = useState(null)

  const refresh = () => loadBugs().then((list) => list && setBugs(list))
  useEffect(() => { refresh() }, [count])

  async function call(path, options) {
    const r = await fetch(`/api/me/bugs${path}`, { headers: { 'Content-Type': 'application/json' }, ...options }).catch(() => null)
    const data = r ? await r.json().catch(() => ({})) : {}
    if (!r?.ok) setNote(data.detail || 'The server is not reachable')
    return r?.ok ? data : null
  }

  async function report(e) {
    e.preventDefault()
    setNote(null)
    const done = await call('', { method: 'POST', body: JSON.stringify({ text, where: tool ? `tool: ${tool.name}` : 'chat', errors: recentErrors }) })
    if (done) { setText(''); setNote('Reported. It stays here until you press Fix.'); refresh() }
  }

  async function fix(bug) {
    setNote(null)
    const done = await call(`/${bug.id}/fix`, { method: 'POST' })
    if (done?.started) openModal(null)
    else if (done?.needs) setNote(done.needs)
  }

  const setStatus = async (bug, status) => { await call(`/${bug.id}`, { method: 'POST', body: JSON.stringify({ status }) }); refresh() }
  const remove = async (bug) => { await call(`/${bug.id}`, { method: 'DELETE' }); refresh() }

  return (
    <Modal title="🐞 Bugs" onClose={() => openModal(null)}>
      <form onSubmit={report} className="space-y-2">
        <textarea className={input} rows={3} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} autoFocus
          placeholder="What went wrong? What did you do just before it?" aria-label="Describe the bug" />
        <button className={primary} disabled={text.trim().length < 3}>Report bug</button>
      </form>
      {note && <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">{note}</p>}
      <div className="mt-5 space-y-2">
        {!bugs.length && <p className="text-sm text-zinc-500">No bugs reported yet.</p>}
        {bugs.map((b) => (
          <div key={b.id} className="rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
            <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-500">
              <span className="rounded-full bg-zinc-100 px-2 py-0.5 font-medium dark:bg-zinc-800">{LABELS[b.status]}</span>
              <span>{b.reporter || 'You'}</span>
              <span>{new Date(b.ts * 1000).toLocaleString()}</span>
              {b.where && <span>{b.where}</span>}
            </div>
            <p className="mt-1.5 whitespace-pre-wrap break-words">{b.text}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {b.status !== 'fixed' && <button className={primary} onClick={() => fix(b)}>Fix with AI</button>}
              {b.status !== 'fixed' && <button className={btn} onClick={() => setStatus(b, 'fixed')}>Mark fixed</button>}
              <button className={btn} onClick={() => remove(b)}>Delete</button>
            </div>
          </div>
        ))}
      </div>
    </Modal>
  )
}

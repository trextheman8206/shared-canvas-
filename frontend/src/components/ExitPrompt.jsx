import { useEffect, useState } from 'react'
import { btn, primary } from './Modal.jsx'

// Pressing X on the window asks this. The window itself calls window.__askExit.
export default function ExitPrompt() {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  useEffect(() => {
    window.__askExit = () => { setError(null); setBusy(false); setOpen(true) }
    return () => { delete window.__askExit }
  }, [])
  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => { if (e.key === 'Escape' && !busy) setOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, busy])
  if (!open) return null
  function closeWindow() {
    if (window.pywebview?.api?.close_now) window.pywebview.api.close_now()
    else window.close()
  }
  async function choose(path) {
    setBusy(true); setError(null)
    try {
      const r = await fetch(path, { method: 'POST' })
      if (!r.ok) throw new Error(`That didn't work (${r.status})`)
      closeWindow()
    } catch (e) { setError(e.message); setBusy(false) }
  }
  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-labelledby="exit-title">
      <div className="w-full max-w-md rounded-xl border border-zinc-200 bg-white p-5 shadow-xl dark:border-zinc-700 dark:bg-zinc-900">
        <h2 id="exit-title" className="mb-3 text-lg font-semibold">Closing Shared Canvas</h2>
        <div className="space-y-2">
          <button autoFocus disabled={busy} className={`${primary} block w-full text-left`} onClick={() => choose('/api/auth/stay')}>
            Stay signed in
            <span className="block text-xs font-normal opacity-80">Open it again without your password, for 30 days. Whisper Flow and notes keep working.</span>
          </button>
          <button disabled={busy} className={`${btn} block w-full text-left`} onClick={() => choose('/api/auth/exit')}>
            Sign out
            <span className="block text-xs font-normal text-zinc-500">Shuts everything down: the AI unloads, and voice keys, notes and your phone's connection stop. You'll need your password next time.</span>
          </button>
          <button disabled={busy} className={`${btn} block w-full`} onClick={() => setOpen(false)}>Cancel</button>
        </div>
        {error && <p className="mt-2 text-sm text-red-600" role="alert">{error}</p>}
      </div>
    </div>
  )
}

import { useEffect, useState } from 'react'

const LABELS = { ANTHROPIC_API_KEY: 'Anthropic (Claude)', OPENAI_API_KEY: 'OpenAI', GEMINI_API_KEY: 'Google Gemini', HF_TOKEN: 'Hugging Face (with write permission, to upload)' }

// Header button + popover for pasting cloud API keys. Keys go to the local backend only and are
// never sent back to the page.
export default function KeysButton({ onSaved }) {
  const [open, setOpen] = useState(false)
  const [keys, setKeys] = useState([])
  const [drafts, setDrafts] = useState({})
  const [status, setStatus] = useState({})

  async function load() {
    setKeys(await (await fetch('/api/keys')).json())
  }
  useEffect(() => { if (open) load() }, [open])

  async function save(env) {
    setStatus((s) => ({ ...s, [env]: 'saving…' }))
    const r = await fetch('/api/keys', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ env, value: drafts[env] || '' }),
    })
    if (!r.ok) {
      const { detail } = await r.json()
      return setStatus((s) => ({ ...s, [env]: detail }))
    }
    setKeys(await r.json())
    setDrafts((d) => ({ ...d, [env]: '' }))
    setStatus((s) => ({ ...s, [env]: 'saved ✓' }))
    onSaved?.()
  }

  return (
    <div className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        className="rounded-md border border-zinc-300 px-2.5 py-1 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
      >
        API keys
      </button>
      {open && (
        <div className="absolute right-0 z-20 mt-1 w-80 rounded-lg border border-zinc-200 bg-white p-3 text-sm shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
          <div className="mb-2 text-xs text-zinc-500">
            Saved to backend/.env on this computer only. Keys are never shown again.
          </div>
          {keys.map((k) => (
            <div key={k.env} className="mb-3">
              <div className="mb-1 flex items-center justify-between">
                <span className="font-medium">{LABELS[k.env] || k.env}</span>
                <span className={`text-xs ${k.set ? 'text-emerald-600' : 'text-zinc-400'}`}>{k.set ? 'set ✓' : 'not set'}</span>
              </div>
              <div className="flex gap-1.5">
                <input
                  type="password"
                  autoComplete="off"
                  placeholder={k.set ? 'paste to replace' : 'paste key'}
                  value={drafts[k.env] || ''}
                  onChange={(e) => setDrafts((d) => ({ ...d, [k.env]: e.target.value }))}
                  onKeyDown={(e) => e.key === 'Enter' && save(k.env)}
                  className="min-w-0 flex-1 rounded-md border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-950"
                />
                <button
                  onClick={() => save(k.env)}
                  disabled={!drafts[k.env]}
                  className="rounded-md bg-accent px-2.5 py-1 text-white disabled:opacity-40"
                >
                  Save
                </button>
              </div>
              {status[k.env] && <div className="mt-1 text-xs text-zinc-500">{status[k.env]}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

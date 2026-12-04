import { useCallback, useEffect, useRef, useState } from 'react'
import { useStore } from '../store'

const select = 'max-w-[18rem] rounded-md border border-zinc-300 bg-white px-2 py-1 text-sm dark:border-zinc-700 dark:bg-zinc-900'

const PROFILE_HINTS = {
  auto: 'quick edits local, heavy tasks cloud',
  'local-only': 'models on this PC only',
  'cloud-only': 'cloud APIs only',
  'offline-demo': 'rule-based mock',
}

function optionLabel(m) {
  const tags = []
  if (m.loaded) tags.push('loaded')
  if (m.vision) tags.push('vision')
  if (m.tools === false) tags.push('no tools')
  const name = m.label || m.id
  return tags.length ? `${name}  ·  ${tags.join(' · ')}` : name
}

// Grouped picker: automatic routing profiles, then every model each provider actually has.
export default function ModelPicker() {
  const gateway = useStore((s) => s.gateway)
  const [groups, setGroups] = useState([])
  const [scanning, setScanning] = useState(false)
  const [scanMessage, setScanMessage] = useState('')
  const [scanError, setScanError] = useState('')
  const [choosing, setChoosing] = useState(false)
  const [error, setError] = useState(null)
  const request = useRef(null)

  const refresh = useCallback(async (force = false) => {
    if (!force && request.current?.force) return
    request.current?.controller.abort()
    const controller = new AbortController()
    request.current = { controller, force }
    setScanning(true)
    setScanError('')
    if (force) setScanMessage('')
    try {
      const response = await fetch(force ? '/api/models?refresh=true' : '/api/models', {
        signal: controller.signal, cache: 'no-store',
      })
      if (!response.ok) throw new Error('The model list could not be refreshed.')
      const next = await response.json()
      if (!Array.isArray(next)) throw new Error('The model list could not be refreshed.')
      if (request.current?.controller !== controller) return
      setGroups(next)
      if (force) {
        const local = next.find((group) => group.provider === 'local')
        setScanMessage(local ? 'Found ' + local.models.length + ' local models' : 'Model list refreshed')
      }
    } catch (e) {
      if (!controller.signal.aborted) setScanError(e.message || 'The model list could not be refreshed.')
    } finally {
      if (request.current?.controller === controller) {
        request.current = null
        setScanning(false)
      }
    }
  }, [])
  useEffect(() => {
    refresh()
    const update = () => refresh()
    window.addEventListener('models-changed', update)
    return () => {
      window.removeEventListener('models-changed', update)
      const current = request.current
      request.current = null
      current?.controller.abort()
    }
  }, [refresh])

  const sel = gateway?.selection
  const value = !sel ? '' : sel.kind === 'profile' ? `profile:${sel.profile}` : `model:${sel.provider}:${sel.model}`
  const listed = groups.some((g) => g.models.some((m) => value === `model:${g.provider}:${m.id}`))

  async function choose(v) {
    setError(null)
    setChoosing(true)
    const [kind, provider, ...rest] = v.split(':')
    const body = kind === 'profile' ? { profile: provider } : { provider, model: rest.join(':') } // ids may contain ':'
    try {
      const response = await fetch('/api/gateway/select', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      if (!response.ok) throw new Error((await response.json()).detail)
      refresh()
    } catch (e) {
      setError(e.message || 'Could not select the model.')
    } finally {
      setChoosing(false)
    }
  }

  return (
    <div className="flex items-center gap-1.5">
      <label className="text-xs text-zinc-500" htmlFor="model-picker">Model</label>
      <select id="model-picker" className={select} value={value} onChange={(e) => choose(e.target.value)}>
        <optgroup label="Automatic routing">
          {Object.keys(gateway?.profiles || {}).map((p) => (
            <option key={p} value={`profile:${p}`}>{p} — {PROFILE_HINTS[p] || 'custom profile'}</option>
          ))}
        </optgroup>
        {sel?.kind === 'model' && !listed && <option value={value}>{sel.model}</option>}
        {groups.map((g) => (
          <optgroup key={g.provider} label={g.reachable ? g.label : `${g.label} — ${g.error}`}>
            {g.models.length === 0 && (
              <option disabled>{g.reachable ? 'no models yet: use 📥 Models' : g.error}</option>
            )}
            {g.models.map((m) => (
              <option key={m.id} value={`model:${g.provider}:${m.id}`} disabled={!g.reachable}>{optionLabel(m)}</option>
            ))}
          </optgroup>
        ))}
      </select>
      <button
        title="Rescan for models"
        aria-label="Rescan for models"
        disabled={scanning}
        onClick={() => refresh(true)}
        className="rounded-md border border-zinc-300 px-2 py-1 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
      >
        <span className={scanning ? 'inline-block animate-spin' : ''}>↻</span>
      </button>
      <button
        title="Download models from Hugging Face, and the mini AI that speeds them up"
        onClick={() => useStore.getState().openModal('models')}
        className="rounded-md border border-zinc-300 px-2 py-1 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
      >
        📥 Models
      </button>
      <SelectionStatus sel={sel} />
      {sel?.kind === 'model' && sel.status === 'error' &&
        <button type="button" className="rounded-md border border-zinc-300 px-2 py-1 text-xs dark:border-zinc-700" disabled={choosing} onClick={() => choose(value)}>Retry load</button>}
      {scanMessage && <span role="status" className="text-xs text-zinc-500">{scanMessage}</span>}
      {scanError && <span role="alert" className="text-xs text-red-600">{scanError}</span>}
      {error && <span role="alert" className="text-xs text-red-600" title={error}>Could not select model</span>}
    </div>
  )
}

function SelectionStatus({ sel }) {
  if (sel?.kind !== 'model') return null
  if (sel.status === 'loading') return <span className="pulse-dot text-xs text-amber-600">loading model…</span>
  if (sel.status === 'error') return <span className="text-xs text-red-600" title={sel.detail}>load failed</span>
  if (sel.vision === false) return <span className="text-xs text-zinc-400" title="This model can't see screenshots">no vision</span>
  return null
}

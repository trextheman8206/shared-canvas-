import { useEffect, useState } from 'react'
import { useStore } from '../store'
import Modal, { btn, input, primary } from './Modal.jsx'

const gb = (n) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`)

async function call(path, options) {
  const r = await fetch(`/api/local/${path}`, { headers: { 'Content-Type': 'application/json' }, ...options })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`)
  return data
}

// Models on this PC, downloads from Hugging Face, and the mini AI. No other app needed.
export default function ModelsModal() {
  const openModal = useStore((s) => s.openModal)
  const live = useStore((s) => s.localai)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState(null)

  const refresh = () => call('status').then(setStatus).catch((e) => setError(e.message))
  const finished = (live?.downloads?.items || []).filter((d) => d.state === 'done').length
  useEffect(() => { refresh() }, [live?.runner?.state, finished])

  const runner = live?.runner || status?.runner
  const runtime = live?.runtime || status?.runtime
  const models = status?.models || []

  async function act(work) {
    setError(null)
    try { await work() } catch (e) { setError(e.message) }
    refresh()
    window.dispatchEvent(new Event('models-changed'))
  }
  const use = (id) => act(() => fetch('/api/gateway/select', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ provider: 'local', model: id }),
  }).then(async (r) => { if (!r.ok) throw new Error((await r.json()).detail) }))
  const remove = (m) => {
    if (confirm(`Delete ${m.name} (${gb(m.size)}) from this PC?`)) act(() => call(`models?id=${encodeURIComponent(m.id)}`, { method: 'DELETE' }))
  }
  const setMini = (mini) => act(() => call('mini', { method: 'POST', body: JSON.stringify({ mini }) }))

  const setGpus = (gpus) => act(() => call('gpus', { method: 'POST', body: JSON.stringify({ gpus }) }))
  const full = models
  const minis = models.filter((m) => m.mini)
  return (
    <Modal title="📥 Models" onClose={() => openModal(null)} wide>
      {error && <p className="mb-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{error}</p>}
      <Runner runner={runner} runtime={runtime} gpu={status?.gpu} onUnload={() => act(() => call('unload', { method: 'POST' }))} />

      <h3 className="mb-2 mt-5 text-sm font-semibold">⚡ Mini AI</h3>
      <p className="mb-2 text-xs text-zinc-500">
        A tiny model guesses the next few words and your real model checks them all at once, which is quicker than writing them
        one by one. Wrong guesses are thrown away, so the answer is still entirely your real model's. On this laptop it more
        than doubled code speed on models too big for the graphics card, but slowed down models that fit, so Automatic only uses it on
        the big ones. It needs a small model from the same family: search for one below, such as qwen2.5 coder 0.5b.
      </p>
      <select className={`${input} mb-1`} value={runner?.settings?.mini || 'auto'} onChange={(e) => setMini(e.target.value)} aria-label="Mini AI">
        <option value="auto">Automatic: use one where it speeds things up</option>
        <option value="repeat">Repeat finder: no extra model, helps when text gets repeated</option>
        <option value="off">Off</option>
        {minis.map((m) => <option key={m.id} value={m.id}>{m.name} ({gb(m.size)})</option>)}
      </select>

      <h3 className="mb-2 mt-5 text-sm font-semibold">Graphics cards</h3>
      <p className="mb-2 text-xs text-zinc-500">
        Measured on this laptop: adding the Radeon took a too-big model from 3.3 to 3.7 tokens a second, but cut a model that fits the
        3050 from 34.6 to 8.7. Automatic uses it only where it helps. Choosing both turns the mini AI off, because the two together ran out of memory.
      </p>
      <select className={`${input} mb-1`} value={runner?.settings?.gpus || 'auto'} onChange={(e) => setGpus(e.target.value)} aria-label="Graphics cards">
        <option value="auto">Automatic: add the second card only for big models</option>
        <option value="both">Always use both</option>
        <option value="main">Main card only</option>
      </select>

      <Devices />

      <Compression />

      <h3 className="mb-2 mt-5 text-sm font-semibold">Models on this PC</h3>
      {!full.length && <p className="text-sm text-zinc-500">None yet. Find one below.</p>}
      <div className="space-y-1.5">
        {Object.entries(full.reduce((groups, m) => { (groups[m.family || m.name] ||= []).push(m); return groups }, {})).map(([family, versions]) => (
          <ModelFamily key={family} family={family} versions={versions.sort((a, b) => a.size - b.size)} runner={runner} use={use} remove={remove} done={refresh} />
        ))}
      </div>

      <h3 className="mb-2 mt-5 text-sm font-semibold">Get a model from Hugging Face</h3>
      <iframe title="Find models" src="/studio?tab=models" className="h-[70vh] w-full rounded-lg border border-zinc-200 dark:border-zinc-800" />
    </Modal>
  )
}

function Compression() {
  const [prefs, setPrefs] = useState(null)
  useEffect(() => { fetch('/api/me/prefs').then((r) => r.json()).then(setPrefs).catch(() => {}) }, [])
  const set = (changes) => fetch('/api/me/prefs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes) }).then((r) => r.json()).then(setPrefs)
  if (!prefs) return null
  const rows = [['compress', 'Compress replies', 'The AI writes the fewest words that keep the meaning, so replies finish sooner.', true],
    ['compress_chat', 'Compress the chat', 'Long tool results from earlier in a chat are shortened, so there’s less to re-read before each reply.', true],
    ['compress_prompt', 'Compress the prompt', 'Sends the local AI shorter tool instructions. Faster, but a small model may use a tool wrongly.', false]]
  return (
    <>
      <h3 className="mb-2 mt-5 text-sm font-semibold">Compression</h3>
      {rows.map(([key, name, about, start]) => (
        <label key={key} className="mb-1 flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={prefs[key] ?? start} onChange={(e) => set({ [key]: e.target.checked })} />
          <span>{name}<span className="block text-xs text-zinc-500">{about}</span></span>
        </label>
      ))}
    </>
  )
}

// One model, in all the sizes you have: pick a version, and choose how it loads.
function ModelFamily({ family, versions, runner, use, remove, done }) {
  const selected = versions.find((m) => runner?.model === m.id)
  const inUse = runner?.state === 'ready' ? selected : null
  const [open, setOpen] = useState(false)
  const [picked, setPicked] = useState(selected?.id || versions[versions.length - 1].id)
  const [layers, setLayers] = useState(0)
  const m = versions.find((v) => v.id === picked) || versions[0]
  const options = m.options || {}
  const [draft, setDraft] = useState(options)
  useEffect(() => { setDraft(m.options || {}) }, [picked])
  useEffect(() => {
    if (open) fetch(`/api/local/layers?id=${encodeURIComponent(m.id)}`).then((r) => r.json()).then((d) => setLayers(d.layers || 0)).catch(() => {})
  }, [open, picked])
  const save = async (next) => {
    setDraft(next)
    await call('model_options', { method: 'POST', body: JSON.stringify({ id: m.id, ...next }) })
    done()
  }
  const on = runner?.model === m.id
  const loading = on && runner.state === 'loading'
  const ready = on && runner.state === 'ready'
  const failed = on && runner.state === 'error'
  const room = loading ? ' · loading…' : ready ? ' · loaded' : failed ? ' · load failed' : ''
  const auto = draft.gpu_layers === undefined || draft.gpu_layers === null
  return (
    <div className={`rounded-lg border p-2 text-sm ${inUse ? 'border-accent' : 'border-zinc-200 dark:border-zinc-800'}`}>
      <div className="flex flex-wrap items-center gap-2">
        <button className="min-w-0 flex-1 break-words text-left" aria-expanded={open} onClick={() => setOpen(!open)}>
          <b className="font-medium">{family}</b>
          <span className="block text-xs text-zinc-500">{versions.length > 1 ? `${versions.length} versions · ` : ''}{inUse ? `using ${inUse.version || gb(inUse.size)}` : gb(versions[0].size)}{m.vision ? ' · can read pictures' : ''}</span>
        </button>
        <button className={ready || loading ? btn : primary} disabled={ready || loading} onClick={() => use(m.id)}>
          {ready ? 'In use' : loading ? 'Loading…' : failed ? 'Retry load' : 'Use'}
        </button>
        <button className={btn} onClick={() => setOpen(!open)}>{open ? 'Close' : 'Options'}</button>
      </div>
      {failed && <p role="alert" className="mt-1 break-words text-xs text-red-600 dark:text-red-400">{runner.detail || 'The model failed to load.'}</p>}
      {open && (
        <div className="mt-2 space-y-3 border-t border-zinc-200 pt-2 dark:border-zinc-800">
          <fieldset>
            <legend className="mb-1 text-xs font-medium">Version</legend>
            {versions.map((v) => (
              <label key={v.id} className="flex items-center gap-2 py-0.5 text-sm">
                <input type="radio" name={`v-${family}`} checked={v.id === m.id} onChange={() => setPicked(v.id)} />
                <span className="flex-1 break-all">{v.version || v.name} <span className="text-xs text-zinc-500">{gb(v.size)}{runner?.model === v.id ? room : ''}</span></span>
                {v.deletable && <button className={btn} onClick={() => remove(v)}>Delete</button>}
              </label>
            ))}
          </fieldset>
          <div>
            <label className="flex items-center gap-2 text-xs font-medium"><input type="checkbox" checked={auto} onChange={(e) => save({ ...draft, gpu_layers: e.target.checked ? null : (layers || 20) })} /> Fill the graphics card automatically</label>
            {!auto && (
              <label className="mt-1 flex items-center gap-2 text-xs">Layers on the graphics card
                <input type="range" className="flex-1" aria-label="Layers on the graphics card" min="0" max={layers || 100} value={draft.gpu_layers} onChange={(e) => setDraft({ ...draft, gpu_layers: Number(e.target.value) })} onPointerUp={() => save(draft)} onKeyUp={() => save(draft)} />
                <span className="w-14 tabular-nums">{draft.gpu_layers}{layers ? ` of ${layers}` : ''}</span>
              </label>
            )}
            <p className="text-xs text-zinc-500">More layers on the card is faster, until it runs out of room. What doesn't fit runs in normal memory, much slower.</p>
          </div>
          <label className="block text-xs font-medium">Where the rest lives
            <select className={`${input} mt-1`} value={draft.memory || 'ssd'} onChange={(e) => save({ ...draft, memory: e.target.value === 'ssd' ? undefined : e.target.value })}>
              <option value="ssd">SSD and memory: lets you run models bigger than your RAM, slower when it reads from the SSD</option>
              <option value="fast_ssd">Fast SSD loading: reads straight off the SSD at full speed. Best for a big model on a fast drive</option>
              <option value="ram">All in memory: slower to load, then no waiting on the SSD</option>
              <option value="locked">All in memory, locked: the steadiest speed, and it holds on to that memory</option>
            </select>
          </label>
          <label className="block text-xs font-medium">Working memory (context), in tokens
            <select className={`${input} mt-1`} value={draft.context || 0} onChange={(e) => save({ ...draft, context: Number(e.target.value) || undefined })}>
              <option value={0}>Standard: 16,384</option>
              {[2048, 4096, 8192, 32768, 65536, 131072].map((n) => <option key={n} value={n}>{n.toLocaleString()}{n < 16384 ? ': less memory and faster, shorter chats' : ': longer chats, more memory'}</option>)}
            </select>
          </label>
        </div>
      )}
    </div>
  )
}

// Other computers lending their power. They show in the model picker once they've got a model.
function Devices() {
  const [devices, setDevices] = useState([])
  const [code, setCode] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    const read = () => fetch('/api/devices').then((r) => r.json()).then(setDevices).catch(() => {})
    read()
    const timer = setInterval(read, 5000)
    return () => clearInterval(timer)
  }, [])
  async function add() {
    setError(null)
    const r = await fetch('/api/devices/code', { method: 'POST' })
    const data = await r.json().catch(() => ({}))
    if (r.ok) setCode(data)
    else setError(data.detail || 'Could not get a code')
  }
  return (
    <>
      <h3 className="mb-2 mt-5 text-sm font-semibold">Other computers</h3>
      <p className="mb-2 text-xs text-zinc-500">Add a stronger computer to run bigger models or get faster replies. Its models then show in the model picker.</p>
      {devices.map((d) => (
        <div key={d.id} className="mb-1.5 rounded-lg border border-zinc-200 p-2 text-sm dark:border-zinc-800">
          <b className="font-medium">{d.name}</b> <span className="text-xs text-zinc-500">{d.owner} · {d.online ? 'connected' : 'offline'}</span>
          {d.online && d.stats?.ram?.total_mb && (
            <span className="block text-xs text-zinc-500">
              RAM {(d.stats.ram.used_mb / 1024).toFixed(1)} of {(d.stats.ram.total_mb / 1024).toFixed(1)} GB
              {d.stats.gpus?.map((g) => ` · ${g.name} ${Math.round(g.usage)}%`).join('')}
            </span>
          )}
        </div>
      ))}
      <button className={btn} onClick={add}>＋ Add a computer</button>
      {error && <p className="mt-1 text-xs text-red-600">{error}</p>}
      {code && (
        <p className="mt-2 rounded-md bg-zinc-100 p-2 text-xs dark:bg-zinc-800">
          A Windows computer: open <b className="break-all">{code.setup}</b> in a browser there and run the file it downloads. It needs Python.
          <br />An Android phone: get the app from <b className="break-all">{code.android}</b>, then enter server <b>{code.server}</b> and code <b>{code.code}</b>.
          <br />The code works once, for 10 minutes.
        </p>
      )}
    </>
  )
}

function Runner({ runner, runtime, gpu, onUnload }) {
  if (runtime?.installing) {
    const pct = runtime.total ? Math.round((100 * runtime.done) / runtime.total) : 0
    return <p className="text-sm">Getting the model runner (first time only)… {pct}%</p>
  }
  const speed = runner?.speed
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg bg-zinc-100 px-3 py-2 text-sm dark:bg-zinc-800">
      <span className="min-w-0 flex-1">
        {runner?.state === 'ready' && <>Running <b>{runner.model}</b>{runner.mini && <> with mini AI <b>{runner.mini}</b></>}</>}
        {runner?.state === 'loading' && <>{runner.detail}</>}
        {runner?.state === 'error' && <span className="text-red-600 dark:text-red-400">{runner.detail}</span>}
        {(!runner || runner.state === 'idle') && 'No model loaded. One loads by itself when you send a message.'}
        {speed?.tokens_per_second > 0 && (
          <span className="block text-xs text-zinc-500">
            Last reply: {speed.tokens_per_second} tokens a second
            {speed.drafted > 0 && ` · mini AI guessed right ${Math.round((100 * speed.accepted) / speed.drafted)}% of the time`}
          </span>
        )}
        {runner?.state === 'ready' && <span className="block text-xs text-zinc-500">{runner.sharing ? 'Sharing: answering two at once, each a little slower, more in total' : 'Just you: every token goes to you, at full speed'}</span>}
        {runner?.state === 'ready' && runner.mapped_moe && <span className="block text-xs text-zinc-500">
          Large MoE load uses the NVIDIA card, system memory, and SSD{runner.context ? ' · ' + runner.context.toLocaleString() + ' context tokens' : ''}
        </span>}
        {gpu && <span className="block text-xs text-zinc-500">Graphics memory: {gb(gpu.free_mb * 1048576)} free of {gb(gpu.total_mb * 1048576)}</span>}
      </span>
      {runner?.state === 'ready' && <button className={btn} onClick={onUnload}>Unload</button>}
    </div>
  )
}

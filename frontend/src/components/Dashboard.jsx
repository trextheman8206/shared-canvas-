import { memo, useEffect, useRef, useState } from 'react'
import { useStore } from '../store'

// A small car-style dash. RAM, CPU and GPU are the speedometers, tokens written are the miles,
// and each temperature is a digital readout. It asks the server only while this window is showing.
const POLL_MS = 3000

function toUnit(celsius, unit) {
  if (celsius == null) return '–'
  return unit === 'F' ? `${Math.round((celsius * 9) / 5 + 32)}°F` : `${Math.round(celsius)}°C`
}

// 0 at lower left, 100 at lower right, swinging over the top like a real dial.
const angle = (percent) => -120 + (Math.max(0, Math.min(100, percent ?? 0)) * 240) / 100

const Dial = memo(function Dial({ label, value, temp, unit, size = 46, title }) {
  const r = 20
  const circumference = 2 * Math.PI * r
  const sweep = (240 / 360) * circumference
  const filled = (Math.max(0, Math.min(100, value ?? 0)) / 100) * sweep
  const hot = (value ?? 0) >= 90 ? '#ef4444' : (value ?? 0) >= 70 ? '#f59e0b' : 'var(--color-accent, #6d5efc)'
  return (
    <div className="flex flex-col items-center leading-none" title={title}>
      <svg viewBox="0 0 48 44" width={size} height={size * 0.92} role="img" aria-label={`${label} ${value == null ? 'unavailable' : `${Math.round(value)} percent`}`}>
        <g transform="rotate(150 24 24)" fill="none" strokeWidth="4" strokeLinecap="round">
          <circle cx="24" cy="24" r={r} stroke="currentColor" strokeOpacity=".18" strokeDasharray={`${sweep} ${circumference}`} />
          <circle cx="24" cy="24" r={r} stroke={hot} strokeDasharray={`${filled} ${circumference}`} />
        </g>
        <g style={{ transform: `rotate(${angle(value)}deg)`, transformOrigin: '24px 24px' }}>
          <line x1="24" y1="24" x2="24" y2="9" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </g>
        <circle cx="24" cy="24" r="2.2" fill="currentColor" />
        <text x="24" y="41" textAnchor="middle" fontSize="8.5" fill="currentColor" fontWeight="700">{label}</text>
      </svg>
      <span className="mt-0.5 whitespace-nowrap font-mono text-[11px] font-semibold tabular-nums">{value == null ? '–' : `${Math.round(value)}%`}</span>
      {temp != null && <span className="font-mono text-[10px] tabular-nums text-zinc-500">{toUnit(temp, unit)}</span>}
    </div>
  )
})

function Odometer({ total }) {
  const digits = String(Math.min(total ?? 0, 99999999)).padStart(7, '0')
  return (
    <span className="inline-flex overflow-hidden rounded border border-zinc-300 font-mono text-[11px] tabular-nums dark:border-zinc-700" aria-label={`${total ?? 0} tokens written`}>
      {[...digits].map((d, i) => (
        <span key={i} className={`px-[2.5px] py-px ${i === digits.length - 1 ? 'bg-accent text-white' : 'bg-zinc-900 text-zinc-100'}`}>{d}</span>
      ))}
    </span>
  )
}

const amount = (kind, v) => (kind === 'cpu' ? `${v}%` : v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${Math.round(v)} MB`)
const contextRows = [
  ['messages', 'Messages', '#3298ee'],
  ['system', 'System prompt', '#d69e22'],
  ['results', 'Tool results', '#b97bd9'],
  ['tools', 'App tools', '#ee7542'],
  ['mcp', 'MCP tools', '#16af99'],
]

function ContextUsage() {
  const measured = useStore((s) => s.contextUsage)
  const chatId = useStore((s) => s.chats?.active)
  const selection = useStore((s) => s.gateway?.selection)
  const runner = useStore((s) => s.localai?.runner)
  const [capacity, setCapacity] = useState(null)
  const [compacting, setCompacting] = useState(false)
  const [problem, setProblem] = useState(null)

  useEffect(() => {
    let controller
    setCapacity(null)
    const read = () => {
      controller?.abort()
      controller = new AbortController()
      const { signal } = controller
      fetch('/api/context', { signal, cache: 'no-store' })
        .then((r) => r.ok ? r.json() : null)
        .then((data) => { if (!signal.aborted) setCapacity(data || {}) })
        .catch(() => { if (!signal.aborted) setCapacity({}) })
    }
    read()
    window.addEventListener('context-compacted', read)
    return () => {
      controller.abort()
      window.removeEventListener('context-compacted', read)
    }
  }, [selection, runner, chatId])

  async function compact() {
    setCompacting(true)
    setProblem(null)
    try {
      const response = await fetch('/api/context/compact', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ chat_id: chatId }),
      })
      const result = await response.json()
      if (!response.ok) throw new Error(result.detail || 'Could not compact this chat.')
      setCapacity((current) => current?.chat_id === chatId ? { ...current, compaction: result } : current)
    } catch (error) {
      setProblem({ chatId, message: error.message })
    } finally {
      setCompacting(false)
    }
  }

  const compaction = capacity?.chat_id === chatId ? capacity?.compaction : null
  const usage = compaction && (measured?.at ?? 0) <= compaction.at ? null : measured
  const counts = usage?.counts || {}
  const estimated = Object.values(counts).reduce((sum, count) => sum + count, 0)
  const used = usage?.input ?? estimated
  const showSpace = usage?.limit && (usage.input != null || !usage.images)
  // Provider totals include template tokens. Allocate them proportionally for a text-only prompt.
  const scale = usage?.input != null && !usage.images && estimated ? used / estimated : 1
  const width = showSpace ? Math.min(100, 100 * used / usage.limit) : 0
  const maximum = capacity?.limit ? `${capacity.limit.toLocaleString()} tokens` : capacity ? 'Unavailable' : 'Reading…'
  return (
    <section aria-label="Model context" className="pt-2">
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-semibold">Context</h2>
        <button type="button" disabled={!chatId || compacting} onClick={compact}
          className="rounded border border-zinc-300 px-2 py-1 hover:border-accent disabled:opacity-50 dark:border-zinc-700"
          title="Summarize older messages for the model and keep your full chat">
          {compacting ? 'Compacting…' : 'Compact chat'}
        </button>
      </div>
      {compaction && <p role="status" className="mt-1 text-[11px] text-accent">
        About {compaction.tokens_saved.toLocaleString()} fewer chat tokens. The full chat is still visible.
      </p>}
      {problem && problem.chatId === chatId && <p role="alert" className="mt-1 text-[11px] text-red-600">{problem.message}</p>}
      <dl className="mt-1 space-y-1 tabular-nums">
        <Row k="Maximum working context" v={maximum} />
        {capacity?.model_max && <Row k="Model context length" v={`${capacity.model_max.toLocaleString()} tokens`} />}
      </dl>
      {capacity?.model && <p className="mt-1 truncate text-[11px] text-zinc-500" title={capacity.model}>
        {capacity.model}{capacity.source === 'loaded' ? ' · Loaded' : capacity.source === 'configured' ? ' · Configured' : ''}
      </p>}
      {capacity?.routed && <p className="mt-1 text-[11px] text-zinc-500">
        {capacity.model ? 'Local model shown. Routing can choose a different model for a request.' : 'The working limit depends on the model chosen for each request.'}
      </p>}
      {usage && <p className="mt-3 truncate text-[11px] text-zinc-500" title={usage.model}>Latest request · {usage.model || 'Selected model'}</p>}
      {usage && <div className="mb-1 mt-1 flex flex-wrap justify-between gap-x-2 tabular-nums">
        <strong>{showSpace ? `${usage.input == null ? '≈' : ''}${Math.round(100 * used / usage.limit)}% input used` : 'Input tokens'}</strong>
        <span>{usage.input == null ? '≈' : ''}{used.toLocaleString()}{usage.limit ? ` / ${usage.limit.toLocaleString()}` : ''}</span>
      </div>}
      <div className="mt-1 flex h-2 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-700" aria-hidden="true" data-testid="context-meter">
        {usage?.images || !estimated
          ? <span className="bg-accent" style={{ width: `${width}%` }} />
          : contextRows.map(([key, , color]) => (
            <span key={key} style={{ backgroundColor: color, width: `${width * (counts[key] || 0) / estimated}%` }} />
          ))}
      </div>
      {usage ? <>
        <dl className="mt-2 space-y-1.5 tabular-nums">
          {contextRows.filter(([key]) => counts[key]).map(([key, label, color]) => (
            <Row key={key} k={<><span aria-hidden="true" className="mr-2 inline-block size-2 rounded-sm" style={{ backgroundColor: color }} />{label}</>}
              v={`≈${Math.round(counts[key] * scale).toLocaleString()}`} />
          ))}
          {showSpace ? <Row k="Free input space" v={`${usage.input == null ? '≈' : ''}${Math.max(0, usage.limit - used).toLocaleString()}`} /> : null}
          {usage.generated != null && <Row k="Generated tokens" v={usage.generated.toLocaleString()} />}
        </dl>
        <p className="mt-2 text-[11px] leading-snug text-zinc-500">
          Breakdown estimated from the request. {usage.images ? `Text split excludes ${usage.images} ${usage.images === 1 ? 'image' : 'images'}. ` : ''}
          {usage.limit ? 'Free input space is measured before generation.' : 'The provider did not report a context limit.'}
        </p>
      </> : <p className="mt-2 text-[11px] text-zinc-500">{compaction ? 'The next model request will measure the compacted context.' : 'No model request measured in this chat yet.'}</p>}
    </section>
  )
}

const clock = (s) => {
  if (s == null || !isFinite(s)) return '–'
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60)
  return h ? `${h} h ${m} min` : `${m} min`
}

// Models being trained right now: ones this app started (live over its channel) and ones started some other way (read from the laptop).
function Training({ runs, gpu }) {
  const job = useStore((s) => s.trainJob)
  const list = (runs || []).map((r) => ({ ...r }))
  if (job?.state === 'running') {
    const same = list.find((r) => r.name === job.name)
    const mine = { name: job.name, kind: job.base ? `From ${job.base}` : 'Model', step: job.step, total: job.total, loss: job.loss, seconds: job.seconds, note: job.note, started: job.started }
    if (same) Object.assign(same, Object.fromEntries(Object.entries(mine).filter(([, v]) => v != null)))
    else list.unshift(mine)
  }
  // Recent speed per run (step and seconds as they come in), so the finish time follows how fast it's going now,
  // not the whole run's average. The server sends its own `eta` for runs it reads from a log; this covers the rest.
  const seen = useRef({})
  for (const r of list) {
    if (!r.step || r.seconds == null) continue
    const samples = (seen.current[r.name] ||= [])
    if (!samples.length || samples[samples.length - 1].step !== r.step) samples.push({ step: r.step, seconds: r.seconds, at: Date.now() })
    if (samples.length > 40) samples.splice(0, samples.length - 40)
  }
  if (!list.length) return null
  return (
    <section aria-label="Training" className="mt-3 border-t border-zinc-200 pt-2 text-xs dark:border-zinc-800">
      <h2 className="mb-1 font-semibold">Training</h2>
      {list.map((r) => {
        const pct = r.pct != null ? r.pct : r.total ? Math.min(100, (100 * (r.step || 0)) / r.total) : null
        let left = null
        if (r.eta) left = Math.max(0, r.eta - Date.now() / 1000)
        else if (r.step && r.total && r.seconds) {
          const samples = seen.current[r.name] || []
          const last = samples[samples.length - 1]
          const earlier = last && [...samples].reverse().find((s) => last.step - s.step >= 20)
          const perStep = earlier && last.seconds > earlier.seconds ? (last.seconds - earlier.seconds) / (last.step - earlier.step) : r.seconds / r.step
          left = Math.max(0, perStep * (r.total - r.step) - (last ? (Date.now() - last.at) / 1000 : 0))
        }
        const done = left != null ? new Date(Date.now() + left * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : null
        return (
          <div key={r.name} className="py-1">
            <div className="flex justify-between gap-2">
              <span className="min-w-0 truncate font-medium" title={r.name}>{r.name}</span>
              <span className="shrink-0 tabular-nums text-zinc-500">{pct == null ? (r.note || 'Starting…') : `${Math.floor(pct)}%`}</span>
            </div>
            <div className="mt-1 h-1.5 overflow-hidden rounded bg-zinc-200 dark:bg-zinc-800" role="progressbar" aria-valuenow={pct == null ? undefined : Math.floor(pct)} aria-valuemin={0} aria-valuemax={100}>
              <div className="h-1.5 rounded bg-accent transition-[width]" style={{ width: `${pct ?? 0}%` }} />
            </div>
            <dl className="mt-1 space-y-0.5 tabular-nums text-zinc-600 dark:text-zinc-300">
              <Row k="Kind" v={r.kind} />
              {r.total ? <Row k="Step" v={`${(r.step || 0).toLocaleString()} of ${r.total.toLocaleString()}`} /> : null}
              {r.tries != null && <Row k="Tasks it finished" v={`${r.wins || 0} of ${r.tries}`} />}
              {r.examples != null && <Row k="Examples saved for training" v={r.examples.toLocaleString()} />}
              {r.task && <Row k="Now practising" v={r.task} />}
              {r.loss != null && <Row k="Loss (lower is better)" v={r.loss} />}
              {r.val_loss != null && <Row k="Validation loss (lower is better)" v={r.val_loss} />}
              {r.learning && <p className="pt-0.5 text-[11px] leading-snug text-zinc-500 dark:text-zinc-400" title="The example it learned from most recently: the task, then the answer it's being taught">Learning now: {r.learning}</p>}
              {left != null && <Row k="Time left" v={`${clock(left)}, done about ${done}`} />}
              {r.peak_gb != null && <Row k="Graphics memory it uses" v={`${r.peak_gb} GB`} />}
              {gpu && <Row k="Running on" v={`${gpu.name.replace(/NVIDIA GeForce |AMD /, '')} · ${Math.round(gpu.usage ?? 0)}% busy`} />}
            </dl>
          </div>
        )
      })}
    </section>
  )
}

// What's using it, with a way to close each one: politely first, so it can ask to save; forcing it is a second, warned step.
function ProcessList({ kind, top, reread }) {
  const [busy, setBusy] = useState(null)
  const [stuck, setStuck] = useState({})
  const [note, setNote] = useState('')
  const close = async (name, force = false) => {
    if (force && !window.confirm(`Force ${name} to close? Anything it hasn't saved is lost.`)) return
    setBusy(name); setNote('')
    const r = await fetch('/api/system/close', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, force }) }).catch(() => null)
    const d = r ? await r.json().catch(() => ({})) : {}
    setBusy(null)
    if (!r?.ok) { setNote(d.detail || 'Couldn\'t close it.'); return }
    setStuck((s) => ({ ...s, [name]: d.still_running > 0 }))
    setNote(d.still_running ? `${name} is still open: it may be asking you to save. Use Force close if it's stuck.` : `Closed ${name}.`)
    reread()
  }
  if (!top) return <p className="text-zinc-500">Looking…</p>
  const rows = top[kind] || []
  if (!rows.length) return <p className="text-zinc-500">{kind === 'cpu' ? 'Nothing much right now.' : kind === 'vram' ? 'Nothing that Windows will name. Other apps\' use may not be listed.' : 'Nothing found.'}</p>
  return (
    <div>
      {rows.map((row) => (
        <div key={row.name} className="flex items-center justify-between gap-2 py-0.5">
          <span className={`min-w-0 flex-1 truncate ${row.name.startsWith('Shared Canvas') ? 'font-medium text-accent' : ''}`}>{row.name}{row.count > 1 ? ` (${row.count})` : ''}</span>
          <span className="shrink-0 tabular-nums text-zinc-500">{amount(kind, row.value)}</span>
          {row.closable ? (
            <button type="button" disabled={busy === row.name} onClick={() => close(row.name, !!stuck[row.name])}
              className={`shrink-0 rounded border px-1.5 py-px text-[10px] ${stuck[row.name] ? 'border-red-400 text-red-600' : 'border-zinc-300 dark:border-zinc-700'} hover:bg-zinc-100 dark:hover:bg-zinc-800`}
              title={stuck[row.name] ? 'Ends it right away, without saving' : 'Asks it to close, like clicking its X'}>
              {busy === row.name ? '…' : stuck[row.name] ? 'Force close' : 'Close'}
            </button>
          ) : <span className="w-[42px] shrink-0" title="Windows or this app needs it" />}
        </div>
      ))}
      {note && <p className="mt-1 text-[11px] text-zinc-500">{note}</p>}
    </div>
  )
}

export default function Dashboard() {
  const [stats, setStats] = useState(null)
  const [pool, setPool] = useState(null)
  const [open, setOpen] = useState(false)
  const unit = useStore((s) => s.prefs?.temp_unit) || 'C'
  const box = useRef(null)
  const live = useStore((s) => s.liveTokens)
  const [hover, setHover] = useState(null)
  const [top, setTop] = useState(null)
  const [tab, setTab] = useState('ram')
  const [reads, setReads] = useState(0)
  const leaving = useRef(null)
  const wanted = open ? (tab === 'context' ? null : tab) : hover
  useEffect(() => {  // only asks while you're looking at the list
    if (!wanted) return undefined
    let stopped = false
    const read = () => fetch('/api/system/top').then((r) => r.json()).then((d) => { if (!stopped) setTop(d) }).catch(() => {})
    read()
    const timer = setInterval(read, 3000)
    return () => { stopped = true; clearInterval(timer) }
  }, [!!wanted, reads])
  const stay = () => clearTimeout(leaving.current)
  const go = () => { clearTimeout(leaving.current); leaving.current = setTimeout(() => setHover(null), 250) }
  const hoverOn = (name) => ({ onMouseEnter: () => { stay(); setHover(name) }, onMouseLeave: go, onFocus: () => setHover(name), onBlur: go })
  const reread = () => setTimeout(() => setReads((n) => n + 1), 300)

  useEffect(() => {
    let timer = null
    let stopped = false
    const read = async () => {
      if (stopped || document.hidden) return
      const r = await fetch('/api/system').catch(() => null)
      if (r?.ok && !stopped) setStats(await r.json())
    }
    const readPool = async () => {
      const r = await fetch('/api/pool').catch(() => null)
      if (r?.ok && !stopped) setPool(await r.json())
    }
    let ticks = 0
    const start = () => {
      clearInterval(timer); read(); readPool()
      timer = setInterval(() => {
        ticks += 1
        if (!document.hasFocus() && ticks % 4) return  // while you're in another program: every 12 seconds
        read()
        if (ticks % 2 === 0) readPool()
      }, POLL_MS)
    }
    const onVisible = () => (document.hidden ? clearInterval(timer) : start())
    start()
    document.addEventListener('visibilitychange', onVisible)
    return () => { stopped = true; clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [])

  useEffect(() => {
    if (!open) return undefined
    const away = (e) => { if (!box.current?.contains(e.target)) setOpen(false) }
    window.addEventListener('mousedown', away)
    return () => window.removeEventListener('mousedown', away)
  }, [open])

  function setUnit(next) {
    fetch('/api/me/prefs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ temp_unit: next }) })
  }

  const main = stats?.gpus?.[0]
  // Memory across everything lending it. Other devices each get their own dials below.
  const pooled = pool?.pools?.ram
  const manyDevices = (pooled?.devices || 0) > 1
  const ramValue = manyDevices && pooled.total_mb ? (100 * pooled.used_mb) / pooled.total_mb : stats?.ram?.usage
  const ramUsed = manyDevices ? pooled.used_mb : stats?.ram?.used_mb
  const ramTotal = manyDevices ? pooled.total_mb : stats?.ram?.total_mb
  const others = (pool?.devices || []).filter((d) => !d.laptop && d.online)
  // The counter climbs while tokens are written; the slower check only corrects it.
  const total = Math.max(stats?.tokens?.total ?? 0, live?.total ?? 0)
  const speed = live?.turn ? live.per_second : stats?.tokens?.per_second
  return (
    <div ref={box} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title="Your computer's dashboard. Click for details."
        aria-expanded={open}
        className="flex items-center gap-1.5 rounded-md border border-zinc-200 px-1.5 py-0.5 hover:bg-zinc-100 dark:border-zinc-800 dark:hover:bg-zinc-900"
      >
        <span {...hoverOn('ram')}><Dial label="RAM" value={ramValue == null ? ramValue : Math.round(ramValue)} temp={manyDevices ? null : stats?.ram?.temp_c} unit={unit} size={40} /></span>
        <span {...hoverOn('cpu')}><Dial label="CPU" value={stats?.cpu?.usage == null ? null : Math.round(stats.cpu.usage)} temp={stats?.cpu?.temp_c} unit={unit} size={40} /></span>
        <span {...hoverOn('vram')}><Dial label="GPU" value={main?.usage == null ? null : Math.round(main.usage)} temp={main?.temp_c} unit={unit} size={40} /></span>
        <span {...hoverOn('disk')}><Dial label="DISK" value={stats?.disk?.usage == null ? null : Math.round(stats.disk.usage)} unit={unit} size={40} /></span>
        <span className="flex flex-col items-end gap-0.5 pl-0.5">
          <Odometer total={total} />
          <span className="text-[10px] tabular-nums text-zinc-500">{speed ? `${speed} tok/s` : 'tokens'}</span>
        </span>
      </button>
      {hover && !open && (
        <div role="tooltip" onMouseEnter={stay} onMouseLeave={go} className="absolute left-0 top-full z-40 w-80 max-w-[calc(100vw-1rem)] rounded-xl border border-zinc-200 bg-white p-3 text-xs shadow-xl dark:border-zinc-800 dark:bg-zinc-900">
          <div className="mb-1 font-semibold">
            {hover === 'disk' ? 'Disk: how busy it is, and how full' : hover === 'ram' ? (ramTotal ? `Memory: ${(ramUsed / 1024).toFixed(1)} of ${(ramTotal / 1024).toFixed(1)} GB` : 'Memory') : hover === 'cpu' ? 'Processor: what\'s using it now' : `Graphics memory${main?.memory_total_mb ? `: ${(main.memory_used_mb / 1024).toFixed(1)} of ${(main.memory_total_mb / 1024).toFixed(1)} GB` : ''}`}
          </div>
          {hover === 'disk' ? <Drives drives={stats?.disk?.drives} busy={stats?.disk?.usage} /> : <ProcessList kind={hover} top={top} reread={reread} />}
        </div>
      )}
      {open && (
        <div className={`absolute ${box.current && box.current.getBoundingClientRect().left < window.innerWidth / 2 ? 'left-0' : 'right-0'} top-full z-40 mt-1 max-h-[calc(100dvh-5rem)] w-80 max-w-[calc(100vw-1rem)] overflow-y-auto rounded-xl border border-zinc-200 bg-white p-3 text-sm shadow-xl dark:border-zinc-800 dark:bg-zinc-900`}>
          <div className="flex flex-wrap justify-around gap-2">
            <Dial label={manyDevices ? 'ALL RAM' : 'RAM'} value={ramValue} temp={manyDevices ? null : stats?.ram?.temp_c} unit={unit} size={72} />
            <Dial label="CPU" value={stats?.cpu?.usage} temp={stats?.cpu?.temp_c} unit={unit} size={72} />
            <Dial label="DISK" value={stats?.disk?.usage} unit={unit} size={72} title="How busy the drive is, the way Task Manager shows it" />
            {stats?.gpus?.map((g, i) => (
              <Dial key={g.name} label={`GPU${stats.gpus.length > 1 ? ` ${i + 1}` : ''}`} value={g.usage} temp={g.temp_c} unit={unit} size={72} title={g.name} />
            ))}
          </div>
          {others.map((d) => (
            <div key={d.id} className="mt-3 border-t border-zinc-200 pt-2 dark:border-zinc-800">
              <div className="mb-1 text-xs font-medium">{d.info?.os === 'Android' ? '📱' : '💻'} {d.name}</div>
              <div className="flex flex-wrap justify-around gap-2">
                <Dial label="RAM" value={d.stats?.ram?.usage} unit={unit} size={60} title={d.stats?.ram?.total_mb ? `${(d.stats.ram.used_mb / 1024).toFixed(1)} of ${(d.stats.ram.total_mb / 1024).toFixed(1)} GB` : ''} />
                <Dial label="CPU" value={d.stats?.cpu?.usage} temp={d.stats?.cpu?.temp_c} unit={unit} size={60} title={d.info?.os === 'Android' ? 'An estimate from how fast its processor is running: Android doesn\'t let apps read the real figure' : ''} />
                {d.stats?.gpus?.map((g, i) => <Dial key={g.name} label={`GPU${d.stats.gpus.length > 1 ? ` ${i + 1}` : ''}`} value={g.usage} temp={g.temp_c} unit={unit} size={60} title={g.name} />)}
              </div>
            </div>
          ))}
          <Training runs={stats?.training} gpu={stats?.gpus?.find((g) => /nvidia/i.test(g.name))} />
          <div className="mt-3 border-t border-zinc-200 pt-2 text-xs dark:border-zinc-800">
            <div className="mb-1 flex gap-1">
              {[['ram', 'Memory'], ['cpu', 'Processor'], ['vram', 'Graphics'], ['context', 'Context']].map(([k, label]) => (
                <button key={k} type="button" aria-pressed={tab === k} onClick={() => setTab(k)}
                  className={`rounded px-2 py-0.5 ${tab === k ? 'bg-accent text-white' : 'border border-zinc-300 dark:border-zinc-700'}`}>{label}</button>
              ))}
            </div>
            {tab === 'context' ? <ContextUsage /> : <ProcessList kind={tab} top={top} reread={reread} />}
          </div>
          <dl className="mt-3 space-y-1 text-xs text-zinc-600 dark:text-zinc-300">
            {ramTotal && <Row k={manyDevices ? `Memory, ${pooled.devices} devices` : 'Memory'} v={`${(ramUsed / 1024).toFixed(1)} of ${(ramTotal / 1024).toFixed(1)} GB`} />}
            {manyDevices && stats?.ram?.total_mb && <Row k="This laptop" v={`${(stats.ram.used_mb / 1024).toFixed(1)} of ${(stats.ram.total_mb / 1024).toFixed(1)} GB`} />}
            {stats?.gpus?.map((g, i) => (
              <Row key={g.name} k={`GPU ${i + 1}`} v={`${g.name.replace(/NVIDIA GeForce |AMD /, '')}${g.memory_total_mb ? `, ${(g.memory_used_mb / 1024).toFixed(1)} of ${(g.memory_total_mb / 1024).toFixed(1)} GB` : ''}`} />
            ))}
            {stats?.gpus?.filter((g) => g.shared_total_mb && (g.memory_total_mb || 0) < 2048).map((g) => (
              // Built-in graphics have a little memory of their own and borrow the rest from RAM, like Task Manager shows.
              <Row key={`${g.name}-shared`} k={`${g.name.replace(/NVIDIA GeForce |AMD | Graphics/g, '')} borrows`} v={`${((g.shared_used_mb || 0) / 1024).toFixed(1)} of ${(g.shared_total_mb / 1024).toFixed(1)} GB of RAM`} />
            ))}
            {(stats?.disk?.drives || []).map((d) => <Row key={d.name} k={`Drive ${d.name}`} v={`${d.used_gb} of ${d.total_gb} GB used`} />)}
            <Row k="Tokens" v={`${total.toLocaleString()} ever, ${Math.max(stats?.tokens?.trip ?? 0, live?.trip ?? 0).toLocaleString()} this trip`} />
          </dl>
          <div className="mt-3 flex items-center gap-2 text-xs">
            <span className="text-zinc-500">Temperature in</span>
            {['C', 'F'].map((u) => (
              <button key={u} type="button" aria-pressed={unit === u} onClick={() => setUnit(u)}
                className={`rounded px-2 py-0.5 ${unit === u ? 'bg-accent text-white' : 'border border-zinc-300 dark:border-zinc-700'}`}>°{u}</button>
            ))}
          </div>
          <p className="mt-2 text-[11px] leading-snug text-zinc-500">
            CPU temperature comes from the sensor Windows reports, which can read lower than the chip itself. Windows doesn't report RAM or Radeon temperatures, so those show –.
          </p>
        </div>
      )}
    </div>
  )
}

function Drives({ drives, busy }) {
  if (!drives?.length) return <p className="text-zinc-500">Looking…</p>
  return (
    <div>
      {drives.map((d) => (
        <div key={d.name} className="py-0.5">
          <div className="flex justify-between gap-3"><span>Drive {d.name}</span><span className="tabular-nums text-zinc-500">{d.used_gb} of {d.total_gb} GB</span></div>
          <div className="mt-0.5 h-1.5 rounded bg-zinc-200 dark:bg-zinc-800"><div className="h-1.5 rounded bg-accent" style={{ width: `${d.usage}%` }} /></div>
        </div>
      ))}
      {busy != null && <p className="mt-1 text-zinc-500">Busy {Math.round(busy)}% of the time right now, the same as Task Manager.</p>}
    </div>
  )
}

function Row({ k, v }) {
  return <div className="flex justify-between gap-3"><dt className="text-zinc-500">{k}</dt><dd className="min-w-0 text-right">{v}</dd></div>
}

import { useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { send } from '../ws'
import Modal, { btn, input, primary } from './Modal.jsx'

const jsonPost = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) })
async function ask(url, options) {
  const r = await fetch(url, options)
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.detail || "That didn't work")
  return data
}

// -- the chat's live plan --------------------------------------------------------------------------
const MARK = { done: '✅', doing: '▶', todo: '⬜' }

export function LivePlan() {
  const plan = useStore((s) => s.taskPlans?.[s.chats?.active])
  const busy = useStore((s) => s.agent.status !== 'idle')
  const [open, setOpen] = useState(true)
  if (!plan) return null
  const done = plan.steps.filter((s) => s.status === 'done').length
  const finished = done === plan.steps.length
  return (
    <div className="shrink-0 border-t border-zinc-200 bg-accent/5 px-3 py-2 text-sm dark:border-zinc-800">
      <div className="flex items-center gap-2">
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} className="flex min-w-0 flex-1 items-center gap-2 text-left font-medium">
          <span>{plan.approved ? '📝 Approved plan' : '📝 Unapproved draft'}</span>
          <span className="tabular-nums text-xs text-zinc-500">{done} of {plan.steps.length} done</span>
          <span className="h-1.5 min-w-8 flex-1 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-800"><span className="block h-full bg-accent transition-all" style={{ width: `${(done * 100) / Math.max(1, plan.steps.length)}%` }} /></span>
          <span className="text-zinc-400">{open ? '▾' : '▸'}</span>
        </button>
        {plan.approved && !busy && !finished && <button type="button" className="rounded-md bg-accent px-2 py-0.5 text-xs font-medium text-white" onClick={() => send({ type: 'plan_continue', id: plan.id })}>Continue plan</button>}
        {!busy && <button type="button" className="rounded-md border border-zinc-300 px-2 py-0.5 text-xs text-red-600 dark:border-zinc-700" onClick={() => send({ type: 'plan_edit', id: plan.id, op: 'delete' })}>🗑 Delete plan</button>}
      </div>
      {open && (
        <>
          <ol className="mt-1.5 max-h-48 space-y-0.5 overflow-y-auto">
            {plan.steps.map((s, i) => (
              <li key={`${i}-${s.text}`} className={`group flex items-start gap-1.5 ${s.status === 'done' ? 'text-zinc-400 line-through' : s.status === 'doing' ? 'font-medium' : ''}`}>
                <span aria-hidden="true">{MARK[s.status] || MARK.todo}</span>
                <span className="w-4 shrink-0 text-right text-xs leading-5 text-zinc-500 no-underline">{i + 1}.</span>
                <span className="min-w-0 flex-1 break-words">{s.text}</span>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  )
}

// -- tokens going up as they're written ------------------------------------------------------------
export function LiveTokens() {
  const live = useStore((s) => s.liveTokens)
  const busy = useStore((s) => s.agent.status !== 'idle')
  if (!busy || !live?.turn) return null
  return (
    <div className="flex items-center gap-2 text-xs tabular-nums text-zinc-500" aria-live="off">
      <span className="pulse-dot inline-block h-1.5 w-1.5 rounded-full bg-accent" />
      <b className="text-accent">~{live.turn.toLocaleString()}</b> generated tokens
      {Object.entries(live.parts || {}).map(([kind, count]) => ` · ${count.toLocaleString()} ${kind}`).join('')}
      {live.turn_rate ? ` · ~${live.turn_rate} tok/s` : ''}
    </div>
  )
}

// -- Settings: the codes to scan -------------------------------------------------------------------
export function PhoneSection({ Section }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const box = useRef(null)
  const wanted = useStore((s) => s.settingsSection)
  useEffect(() => {
    ask('/api/me/phone_links').then(setData).catch((e) => setError(e.message))
  }, [])
  useEffect(() => {
    if (wanted === 'phone') {
      box.current?.scrollIntoView({ block: 'start' })
      useStore.setState({ settingsSection: null })
    }
  }, [wanted, data])
  return (
    <div ref={box}>
      <Section title="Get it on your phone" hint={data?.same_network === false ? "Point your phone's camera at a code. With Tailscale on your phone, these work on any network." : "Point your phone's camera at a code. Your phone has to be on the same Wi-Fi as this computer."}>
        {error && <p className="text-xs text-red-600">{error}</p>}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {data?.links.map((l) => (
            <div key={l.url} className="flex gap-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
              <div className="w-32 shrink-0 overflow-hidden rounded bg-white [&>svg]:h-auto [&>svg]:w-full" role="img" aria-label={`Code to scan: ${l.label}`} dangerouslySetInnerHTML={{ __html: l.svg }} />
              <div className="min-w-0 text-xs">
                <b className="text-sm">{l.label}</b>
                <p className="my-1 text-zinc-500">{l.about}</p>
                <a className="break-all text-accent underline" href={l.url}>{l.url}</a>
              </div>
            </div>
          ))}
        </div>
      </Section>
    </div>
  )
}

// -- Settings: what's connected, what it adds up to, and its files -----------------------------------
const gigabytes = (mb) => (mb >= 1048576 ? `${(mb / 1048576).toFixed(1)} TB` : `${(mb / 1024).toFixed(1)} GB`)

function PoolMeter({ label, pool }) {
  const percent = pool?.total_mb ? Math.min(100, (100 * pool.used_mb) / pool.total_mb) : 0
  return (
    <div className="rounded-lg border border-zinc-200 p-2 dark:border-zinc-800">
      <div className="flex justify-between text-xs"><b>{label}</b><span className="text-zinc-500">{pool?.devices || 0} device{pool?.devices === 1 ? '' : 's'}</span></div>
      <div className="my-1 text-lg font-semibold">{pool?.total_mb ? gigabytes(pool.total_mb) : 'None'}</div>
      <div className="h-1.5 overflow-hidden rounded bg-zinc-200 dark:bg-zinc-800"><div className="h-full rounded bg-accent" style={{ width: `${percent}%` }} /></div>
      {pool?.total_mb > 0 && <div className="mt-1 text-[11px] text-zinc-500">{gigabytes(pool.used_mb)} in use</div>}
    </div>
  )
}

function DeviceFiles({ device, onClose }) {
  const [trail, setTrail] = useState([''])
  const [items, setItems] = useState(null)
  const [error, setError] = useState(null)
  const path = trail[trail.length - 1]
  useEffect(() => {
    setItems(null)
    setError(null)
    ask(`/api/pool/${device.id}/files?path=${encodeURIComponent(path)}`).then((d) => setItems(d.items)).catch((e) => setError(e.message))
  }, [device.id, path])
  return (
    <div className="mt-2 rounded-lg border border-zinc-200 p-2 text-xs dark:border-zinc-800">
      <div className="mb-1 flex items-center gap-2">
        <b className="min-w-0 flex-1 truncate">{device.name}{path ? `: ${path}` : ''}</b>
        {trail.length > 1 && <button className={btn} onClick={() => setTrail(trail.slice(0, -1))}>Back</button>}
        <button className={btn} onClick={onClose}>Close</button>
      </div>
      {error && <p className="text-red-600">{error}</p>}
      {!items && !error && <p className="text-zinc-500">Looking…</p>}
      {items?.length === 0 && <p className="text-zinc-500">Nothing here.</p>}
      <ul className="max-h-60 overflow-y-auto">
        {items?.map((f) => (
          <li key={f.path} className="flex items-center gap-2 border-t border-zinc-100 py-1 dark:border-zinc-800/60">
            {f.folder
              ? <button className="min-w-0 flex-1 truncate text-left hover:underline" onClick={() => setTrail([...trail, f.path])}>📁 {f.name}</button>
              : <a className="min-w-0 flex-1 truncate hover:underline" href={`/api/pool/${device.id}/file?path=${encodeURIComponent(f.path)}`} title="Download (8 MB at most)">📄 {f.name}</a>}
            {!f.folder && <span className="text-zinc-500">{f.size >= 1048576 ? `${(f.size / 1048576).toFixed(1)} MB` : `${Math.ceil(f.size / 1024)} KB`}</span>}
          </li>
        ))}
      </ul>
    </div>
  )
}

export function DevicesSection({ Section }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [browsing, setBrowsing] = useState(null)
  const [linux, setLinux] = useState(null)
  const load = () => ask('/api/pool').then(setData).catch((e) => setError(e.message))
  useEffect(() => {
    load()
    const timer = setInterval(load, 8000)
    return () => clearInterval(timer)
  }, [])
  async function remove(d) {
    if (!window.confirm(`Disconnect ${d.name}? It'll need a new code to connect again.`)) return
    await fetch(`/api/pool/${d.id}`, { method: 'DELETE' })
    load()
  }
  return (
    <Section title="Connected devices" hint="Everything connected, and what they add up to. Each device keeps its own memory, so one model can't spread across them: a bigger total means more places to run things, not one bigger computer. Users' devices count only for what they switch on.">
      {error && <p className="text-xs text-red-600">{error}</p>}
      <button className={`${btn} mb-2`} onClick={async () => setLinux(await ask('/api/devices/code', { method: 'POST' }))}>🍓 Add a Raspberry Pi or Linux computer</button>
      {linux && (
        <div className="mb-2 rounded-md bg-zinc-100 p-2 text-xs dark:bg-zinc-800">
          On that computer, open a terminal and paste this. It sets the clock, installs what it needs and connects. The code works once, for 10 minutes.
          <code className="mt-1 block select-all break-all rounded bg-black/20 p-1.5 font-mono">{linux.linux}</code>
        </div>
      )}
      <div className="mb-2 grid grid-cols-3 gap-2">
        <PoolMeter label="RAM" pool={data?.pools.ram} />
        <PoolMeter label="VRAM" pool={data?.pools.vram} />
        <PoolMeter label="Storage" pool={data?.pools.storage} />
      </div>
      <ul className="space-y-1.5 text-sm">
        {data?.devices.map((d) => (
          <li key={d.id} className="rounded-lg border border-zinc-200 p-2 dark:border-zinc-800">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden>{d.online ? '🟢' : '⚪'}</span>
              <b className="min-w-0 flex-1 truncate font-medium">{d.name}</b>
              <span className="text-xs text-zinc-500">{d.owner} · {d.online ? 'connected' : 'offline'}</span>
              {d.online && (d.mine || d.share?.storage) && <button className={btn} onClick={() => setBrowsing(browsing?.id === d.id ? null : d)}>Files</button>}
              {!d.laptop && <button className={`${btn} text-red-600`} onClick={() => remove(d)}>Disconnect</button>}
            </div>
            {d.online && d.stats?.ram?.total_mb && (
              <p className="mt-1 text-xs text-zinc-500">
                RAM {gigabytes(d.stats.ram.used_mb)} of {gigabytes(d.stats.ram.total_mb)}
                {d.stats.gpus?.filter((g) => g.memory_total_mb).map((g) => ` · VRAM ${gigabytes(g.memory_used_mb)} of ${gigabytes(g.memory_total_mb)}`).join('')}
                {d.stats.disk?.total_mb ? ` · Storage ${gigabytes(d.stats.disk.used_mb)} of ${gigabytes(d.stats.disk.total_mb)}` : ''}
              </p>
            )}
            {!d.laptop && !d.mine && <p className="mt-1 text-xs text-zinc-500">Lending: {['ram', 'vram', 'storage'].filter((k) => d.share?.[k]).join(', ').toUpperCase() || 'nothing'}</p>}
            {browsing?.id === d.id && <DeviceFiles device={d} onClose={() => setBrowsing(null)} />}
          </li>
        ))}
      </ul>
    </Section>
  )
}

// -- Settings: the people using this, the same list as on the phone --------------------------------
export function UsersSection({ Section }) {
  const [users, setUsers] = useState(null)
  const [error, setError] = useState(null)
  const load = () => ask('/api/people').then((d) => setUsers(d.users)).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  async function act(user, action, amount) {
    setError(null)
    const r = await fetch(`/api/people/${user.user_id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, ...(amount == null ? {} : { amount }) }) })
    if (!r.ok) setError((await r.json().catch(() => ({}))).detail || 'That did not work')
    load()
  }
  async function remove(user) {
    if (!window.confirm(`Remove ${user.username}? Their account goes, and they'd have to sign up again.`)) return
    const r = await fetch(`/api/people/${user.user_id}`, { method: 'DELETE' })
    if (!r.ok) setError((await r.json().catch(() => ({}))).detail || 'That did not work')
    load()
  }
  return (
    <Section title="Users" hint="Everyone with an account. This is the one thing the laptop and your phone share, so what you do here shows on both.">
      {error && <p className="mb-1 text-xs text-red-600">{error}</p>}
      {users?.length === 0 && <p className="text-xs text-zinc-500">Nobody has signed up yet.</p>}
      <ul className="space-y-1.5 text-sm">
        {users?.map((u) => (
          <li key={u.user_id} className="flex flex-wrap items-center gap-2 rounded-lg border border-zinc-200 p-2 dark:border-zinc-800">
            <span aria-hidden>{u.connected ? '🟢' : '⚪'}</span>
            <b className="font-medium">{u.username}</b>
            <span className="min-w-0 flex-1 text-xs text-zinc-500">{Number(u.used_tokens || 0).toLocaleString()} of {Number(u.daily_limit || 0).toLocaleString()} tokens today{u.status === 'banned' ? ' · banned' : ''}</span>
            {u.connected && <button className={btn} onClick={() => act(u, 'kick')}>Kick</button>}
            <button className={btn} onClick={() => act(u, u.status === 'banned' ? 'unban' : 'ban')}>{u.status === 'banned' ? 'Unban' : 'Ban'}</button>
            <button className={`${btn} text-red-600`} onClick={() => remove(u)}>Remove</button>
          </li>
        ))}
      </ul>
    </Section>
  )
}

// -- Settings: Pen, the design app ---------------------------------------------------------------------------
export function PenSection({ Section }) {
  const [state, setState] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => { ask('/api/pen').then(setState).catch(() => {}) }, [])
  if (!state?.installed) return null
  const change = async (on) => {
    setError(null)
    try { setState(await ask('/api/pen', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on }) })) } catch (e) { setError(e.message) }
  }
  return (
    <Section title="Pen" hint="Lets your AI work on designs in Pen, the design app on this laptop. Say what you want designed, with Pen open. It asks first, the same as other apps' tools.">
      <button className={state.connected ? btn : primary} onClick={() => change(!state.connected)}>{state.connected ? 'Disconnect Pen' : 'Connect Pen'}</button>
      {error && <p className="mt-1 text-xs text-red-600">{error}</p>}
    </Section>
  )
}

// -- Settings: how fast the AI has been -------------------------------------------------------------------
const tokenTime = (at) => {
  const date = new Date(at * 1000)
  return date.toLocaleDateString() + ' ' + date.toLocaleTimeString(undefined, {
    hour: 'numeric', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 1,
  })
}

export function TokenHistorySection({ Section }) {
  const [view, setView] = useState(null)
  const [nav, setNav] = useState([null])
  const [live, setLive] = useState(null)
  const [local, setLocal] = useState(null)
  const [localAt, setLocalAt] = useState(0)
  const [error, setError] = useState('')
  const before = nav.at(-1)
  useEffect(() => {
    if (!view) return undefined
    let active = true, busy = false
    const load = async () => {
      if (busy) return
      busy = true
      try {
        if (view === 'live') {
          const page = await ask('/api/system/token-log' + (before ? '?before=' + before : ''))
          if (active) setLive(page)
        } else {
          const rows = await ask('/api/local/history?retained=true')
          if (active) setLocal([...rows].reverse())
        }
        if (active) setError('')
      } catch (e) {
        if (active) setError(e.message || 'Could not read the token log.')
      } finally { busy = false }
    }
    load()
    const timer = view === 'live' && !before ? setInterval(load, 2500) : null
    return () => { active = false; if (timer) clearInterval(timer) }
  }, [view, before])

  const rows = view === 'live' ? live?.rows : local?.slice(localAt, localAt + 100)
  const chart = rows?.slice(0, 80).reverse() || []
  const chartPeak = Math.max(1, ...chart.map((p) => p.speed))
  const latest = !before && !localAt
  const older = view === 'live' ? live?.before : local && localAt + 100 < local.length
  const changePage = (direction) => {
    if (view === 'live') {
      setLive(null)
      setNav((value) => direction > 0 ? [...value, live.before] : value.slice(0, -1))
    } else setLocalAt((i) => i + direction * 100)
  }
  const select = (next) => {
    setError(''); setNav([null]); setLocalAt(0)
    setView(next)
  }
  return (
    <Section title="Token log" hint="See how the token speed changed while your AI was writing, and the average speed of completed local replies.">
      {!view ? <button className={btn} onClick={() => select('live')}>Show token log</button> : <>
        <div className="flex flex-wrap gap-2">
          <button className={btn} aria-pressed={view === 'live'} onClick={() => select('live')}>Live speed changes</button>
          <button className={btn} aria-pressed={view === 'local'} onClick={() => select('local')}>Local reply averages</button>
          <button className={btn} onClick={() => select(null)}>Hide token log</button>
        </div>
        <p className="mt-2 text-xs text-zinc-500">{view === 'live'
          ? 'The dashboard rate is a rolling estimate. Short bursts can be faster than the average for a full reply.'
          : 'These are the local model runner’s averages for completed replies, including earlier replies still saved on this laptop.'}</p>
        {view === 'live' && live && <p className="mt-2 text-sm"><b>{live.total.toLocaleString()}</b> tokens counted overall · <b>{live.peak} t/s</b> highest recorded live rate</p>}
        {error && <p className="mt-2 text-sm text-red-600" role="alert">{error}</p>}
        {!rows && !error && <p className="mt-2 text-sm text-zinc-500">Loading…</p>}
        {rows && !rows.length && <p className="mt-2 text-sm text-zinc-500">{view === 'live' ? 'Live speed recording starts with your next reply.' : 'No local reply averages have been saved yet.'}</p>}
        {rows?.length > 0 && <>
          <div className="mt-2 flex h-12 items-end gap-px" role="img" aria-label="Recorded token speeds, oldest on the left">
            {chart.map((r, i) => <span key={r.id ?? i} className="min-w-0 flex-1 rounded-t bg-accent" style={{ height: Math.max(3, r.speed * 100 / chartPeak) + '%' }} title={tokenTime(r.at) + ' · ' + r.speed + ' t/s'} />)}
          </div>
          <div className="mt-2 max-h-64 overflow-y-auto rounded-lg border border-zinc-200 dark:border-zinc-800">
            {rows.map((r, i) => (
              <div key={r.id ?? i} className="flex gap-3 border-b border-zinc-100 px-2 py-1.5 text-xs last:border-0 dark:border-zinc-800/60">
                <b className="w-16 shrink-0 tabular-nums">{r.speed} t/s</b>
                <span className="min-w-0 flex-1">{view === 'live' ? <>
                  {tokenTime(r.at)} <span className="text-zinc-500">· {r.total.toLocaleString()} total tokens</span>
                </> : <>
                  <span className="block truncate">{r.task || r.model || 'Local reply'}</span>
                  <span className="block text-zinc-500">{tokenTime(r.at)} · {r.tokens} tokens · {r.model}{r.sharing ? ' · sharing' : ''}</span>
                </>}</span>
              </div>
            ))}
          </div>
        </>}
        {(!latest || older) && <div className="mt-2 flex gap-2">
          <button className={btn} disabled={latest} onClick={() => changePage(-1)}>Newer</button>
          <button className={btn} disabled={!older} onClick={() => changePage(1)}>Older</button>
        </div>}
      </>}
    </Section>
  )
}

// -- Settings: every keyboard shortcut ------------------------------------------------------------------
const SHORTCUTS = [
  ['talk', 'Talk to the AI', 'Hold it and speak.', 'ctrl+v'],
  ['type', 'Type with your voice', 'Hold it and speak, or tap it twice to talk hands free, then press it again when you’re done.', 'ctrl+c'],
  ['notes', 'Take notes', 'Hold it to start or stop writing down a conversation.', 'ctrl+n'],
  ['arrow', 'Screenshot with an arrow', 'Capture the screen and point the AI at something. The image stays here until you send it.', 'ctrl+s'],
  ['fullscreen', 'Full screen', 'Makes this window fill the screen, and back.', 'f11'],
]
const MORE_SHORTCUTS = (k) => [
  ['Chat and windows', [
    ['Enter', 'Send your chat message, or review it if Review before sending is on'],
    ['/', 'Show the chat slash commands'],
    ['Enter in Tools search', 'Open the first result'],
    ['Enter in an API key field', 'Save the key'],
    ['Enter in the model download field', 'Look up the Hugging Face model or URL'],
    ['Esc', 'Close a dialog, cancel shortcut editing, or dismiss the floating chat'],
    ['F9', 'Stop recording a demonstration for the agent'],
    ['Mouse to the top-left corner', 'Emergency stop for computer use'],
  ]],
  ['Whisper Flow (your voice box)', [
    [`${k('type')}, tapped twice`, 'Talk hands free: it types whatever you say, wherever you are'],
    [k('type'), 'While talking hands free: finish, and put the words in'],
    ['Esc', 'While talking hands free: stop, and throw it away'],
    ['Hover the voice box', 'Note taker and Copy last'],
    ['Drag the voice box', 'Move it anywhere on the screen'],
  ]],
  ['Screenshot with an arrow', [
    [k('arrow'), 'Open the screenshot overlay from Windows'],
    ['Drag', 'Draw the arrow from its tail to its tip; then drag a frame around the area to share'],
    ['Enter', 'Advance after drawing the arrow and framing the area; then send after typing your request'],
    ['Esc', 'Close the overlay without sending'],
    ['Arrow keys on the angle dial', 'Change the default arrow angle in Settings by 5°'],
  ]],
  ['Whiteboard', [
    ['Ctrl + Z / Ctrl + Y or Ctrl + Shift + Z', 'Undo or redo a board edit'],
    ['V / S / R / O', 'Move / sticky note / box / ellipse'],
    ['A / P / E', 'Arrow / pen / erase'],
    ['Space + drag', 'Pan the board'],
    ['Ctrl + Enter', 'Save the note you are editing, even if it is blank'],
    ['Esc', 'Cancel the current note edit'],
  ]],
  ['Kanban board', [
    ['Ctrl + Z / Ctrl + Y or Ctrl + Shift + Z', 'Undo or redo adding, moving, or deleting a card'],
  ]],
  ['Code', [
    ['Ctrl + Z / Ctrl + Y', 'Undo or redo typing in the editor'],
    ['Ctrl + Enter', 'Run the HTML or JavaScript preview, or check Python syntax'],
    ['Tab in the editor', 'Indent by two spaces'],
    ['Enter / Esc in Save as a tool', 'Save the tool / cancel'],
  ]],
  ['Table', [
    ['Arrow keys / Tab', 'Select an adjacent cell / move right'],
    ['Enter / F2 / type', 'Start editing the selected cell'],
    ['Delete / Backspace', 'Clear the selected cell'],
    ['Enter / Tab while editing', 'Save and move down / right'],
    ['Esc while editing', 'Cancel the edit'],
    ['Enter in the formula field', 'Save the formula'],
  ]],
  ['Flipbook', [
    ['B / P / M / E', 'Brush / pencil / marker / eraser'],
    ['G / I / L / R / O / H', 'Fill / pick color / line / box / circle / hand'],
    ['Space + drag', 'Pan the canvas'],
    ['0', 'Fit the canvas to the window'],
    ['Ctrl + Z / Ctrl + Y', 'Undo / redo'],
    [', / .', 'Previous / next frame'],
    ['N / D', 'New frame / duplicate frame'],
    ['Enter', 'Play or stop the animation'],
    ['[ / ]', 'Decrease / increase the brush size'],
  ]],
  ['Visual App Builder', [
    ['Ctrl + Z / Ctrl + Shift + Z', 'Undo / redo'],
    ['Delete', 'Remove the selected component'],
  ]],
  ['Other tools', [
    ['Enter / Esc in Calculator', 'Evaluate / clear the input'],
    ['Enter in Checklist, Kanban, or Timers', 'Save the item or name you are editing; add a card in Kanban’s new card field'],
    ['Enter in Notebook’s question field', 'Ask about the notebook'],
    ['Esc in Planner', 'Close the event editor'],
  ]],
  ['Windows', [
    ['Win + Shift + S', 'Windows\' own screenshot tool. The app never takes this one, so it always works'],
  ]],
]
const showKeys = (text) => String(text).split('+').filter(Boolean).map((p) => (p.length > 1 ? p[0].toUpperCase() + p.slice(1) : p.toUpperCase())).join(' + ')
const CODE_NAMES = { Space: 'space', Enter: 'enter', Backspace: 'backspace', Insert: 'insert', Delete: 'delete', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown', ArrowLeft: 'left', ArrowUp: 'up', ArrowRight: 'right', ArrowDown: 'down', Pause: 'pause', Semicolon: ';', Equal: '=', Comma: ',', Minus: '-', Period: '.', Slash: '/', Backquote: '`', BracketLeft: '[', Backslash: '\\', BracketRight: ']', Quote: "'" }
function keysFrom(e) {
  const key = /^Key[A-Z]$/.test(e.code) ? e.code[3].toLowerCase() : /^Digit\d$/.test(e.code) ? e.code[5] : /^F\d+$/.test(e.code) ? e.code.toLowerCase() : CODE_NAMES[e.code]
  if (!key) return null // only Ctrl or Shift so far
  return [e.ctrlKey && 'ctrl', e.altKey && 'alt', e.shiftKey && 'shift', e.metaKey && 'win', key].filter(Boolean).join('+')
}

export function ShortcutsSection({ Section, settings, save }) {
  const [choosing, setChoosing] = useState(null)
  const [error, setError] = useState(null)
  const [arrowProblem, setArrowProblem] = useState('')
  const chosen = settings.shortcuts || {}
  const recording = (on) => fetch('/api/shortcuts/recording', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on }) }).catch(() => {})
  const check = () => setTimeout(() => ask('/api/shortcuts').then((s) => setArrowProblem(s.arrow_problem)).catch(() => {}), 500)
  useEffect(() => { check() }, [])
  async function change(next) {
    setError(null)
    try {
      const r = await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ shortcuts: next }) })
      if (!r.ok) throw new Error((await r.json()).detail)
      await save({})
      check()
    } catch (e) { setError(e.message) }
  }
  useEffect(() => {
    if (!choosing) return undefined
    recording(true)
    window.__choosingKeys = true // Esc here cancels this, and doesn't also close Settings
    const onKey = (e) => {
      e.preventDefault()
      e.stopImmediatePropagation()
      if (e.code === 'Escape') { setChoosing(null); return }
      const keys = keysFrom(e)
      if (!keys) return
      change({ ...chosen, [choosing]: keys })
      setChoosing(null)
    }
    window.addEventListener('keydown', onKey, true)
    return () => { window.removeEventListener('keydown', onKey, true); setTimeout(() => { window.__choosingKeys = false }, 0); recording(false) }
  }, [choosing])
  const allDefault = SHORTCUTS.every(([id, , , start]) => (chosen[id] || start) === start)
  return (
    <Section title="Keyboard shortcuts" hint="Click a shortcut at the top to change it. Shortcuts for a canvas tool work while that tool has focus.">
      <div className="space-y-1.5">
        {SHORTCUTS.map(([id, name, about, start]) => {
          const now = chosen[id] || start
          return (
            <div key={id} className="flex flex-wrap items-center gap-2 rounded-lg border border-zinc-200 p-2 dark:border-zinc-800">
              <span className="min-w-40 flex-1 text-sm">{name}<span className="block text-xs text-zinc-500">{about}</span></span>
              <button aria-label={`Change the shortcut for ${name}`} className={`${btn} min-w-28 font-mono ${choosing === id ? 'border-accent text-accent' : ''}`} onClick={() => setChoosing(choosing === id ? null : id)}>
                {choosing === id ? 'Press new keys…' : showKeys(now)}
              </button>
              {now !== start && <button className={btn} onClick={() => change({ ...chosen, [id]: start })}>Reset</button>}
              {id === 'arrow' && <label className="flex w-full items-center gap-2 text-xs">
                <input type="checkbox" checked={settings.capture_hotkey !== false} onChange={(e) => save({ capture_hotkey: e.target.checked })} />
                Enable the screenshot shortcut
              </label>}
            </div>
          )
        })}
      </div>
      {error && <p className="mt-2 text-sm text-red-600" role="alert">{error}</p>}
      {arrowProblem && <p className="mt-2 text-sm text-red-600" role="alert">The arrow tool's shortcut isn't working: {arrowProblem}. Choose a different one.</p>}
      {!allDefault && <button className={`${btn} mt-2`} onClick={() => change({})}>Put them all back</button>}
      {MORE_SHORTCUTS((id) => showKeys(chosen[id] || SHORTCUTS.find((s) => s[0] === id)[3])).map(([group, rows]) => (
        <details key={group} className="mt-2 rounded-md border border-zinc-200 p-2 dark:border-zinc-800">
          <summary className="cursor-pointer text-xs font-semibold">{group}</summary>
          <dl className="mt-2 grid grid-cols-[minmax(0,auto)_1fr] gap-x-3 gap-y-1 text-xs text-zinc-500">
            {rows.map(([key, about]) => <div key={key + about} className="contents"><dt className="font-medium">{key}</dt><dd>{about}</dd></div>)}
          </dl>
        </details>
      ))}
    </Section>
  )
}

// -- Settings: voice ---------------------------------------------------------------------------------
export function VoiceSection({ Section, settings, save }) {
  const [state, setState] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const load = () => ask('/api/voice').then(setState).catch((e) => setError(e.message))
  useEffect(() => { load() }, [settings.voice_keys])
  async function learn() {
    setBusy(true); setError(null)
    try { await ask('/api/voice/learn', { method: 'POST' }); await load() } catch (e) { setError(e.message) }
    setBusy(false)
  }
  async function forget() {
    if (!window.confirm('Forget your voice? It will stop telling you apart from other people.')) return
    await ask('/api/voice/print', { method: 'DELETE' }); load()
  }
  const [talkKey, typeKey, notesKey] = [settings.shortcuts?.talk || 'ctrl+v', settings.shortcuts?.type || 'ctrl+c', settings.shortcuts?.notes || 'ctrl+n'].map(showKeys)
  const keys = [[`Hold ${talkKey}`, 'Talk to the AI. Say “Hey Nova, open Blender”, or “Wait, Nova, stop”.'], [`Hold ${typeKey}`, 'Type with your voice into whatever app you’re in. The AI doesn’t see it.'], [`Tap ${typeKey} twice`, `The same, without holding. Press ${typeKey} again when you’re done, or Esc to cancel.`], [`Hold ${notesKey}`, 'Take notes of a conversation, with who said what. Hold again to stop.']]
  return (
    <Section title="Voice" hint="Nothing listens until you hold a key. A quick tap still pastes, copies or opens as normal, and these work in every app.">
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={settings.voice_keys !== false} onChange={(e) => save({ voice_keys: e.target.checked })} />
        Agent / Whisper Flow controls
      </label>
      <label className="mt-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={settings.keep_running !== false} onChange={(e) => save({ keep_running: e.target.checked })} />
        Keep Whisper Flow and notes working after I close the app. The character goes away, and talking to the AI waits until you open the app again.
      </label>
      <label className="mt-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={settings.voice_pill !== false} onChange={(e) => save({ voice_pill: e.target.checked })} />
        Keep the little voice box on screen. Hover it for Note taker and Copy last, and drag it anywhere.
      </label>
      <label className="mt-1 flex items-center gap-2 text-sm">
        <input type="color" aria-label="Voice box color" value={settings.voice_color || '#22d3ee'} onChange={(e) => save({ voice_color: e.target.value })} className="h-6 w-8 rounded" />
        Voice box color
      </label>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        {keys.map(([key, about]) => <div key={key} className="contents"><dt className="font-medium">{key}</dt><dd className="text-zinc-500">{about}</dd></div>)}
      </dl>
      <label className="mt-3 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={settings.noise_filter !== false} onChange={(e) => save({ noise_filter: e.target.checked })} />
        Take out background noise
      </label>
      <label className="mt-1 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={settings.voice_only_me !== false} onChange={(e) => save({ voice_only_me: e.target.checked })} />
        Ignore other people’s voices when I talk to the AI or type
      </label>
      <p className="mb-2 mt-1 text-xs text-zinc-500">This needs your voice. Press the button and read anything out loud in your normal voice for 15 seconds. It keeps only a description of how you sound, on this laptop, not a recording. Also how Voice Notes tells you from people in the room.</p>
      <div className="flex flex-wrap items-center gap-2">
        <button className={primary} disabled={busy} onClick={learn}>{busy ? 'Listening: read out loud…' : state?.knows_my_voice ? 'Learn my voice again' : 'Learn my voice'}</button>
        {state?.knows_my_voice && <><span className="text-xs text-emerald-600 dark:text-emerald-400">It knows your voice</span><button className={btn} onClick={forget}>Forget it</button></>}
      </div>
      {(error || state?.problem) && <p className="mt-1 text-xs text-red-600">{error || state.problem}</p>}
    </Section>
  )
}

// -- Settings: who shows up when you talk -------------------------------------------------------------
const LOOK_DEFAULTS = { size: 1, color: '#23a5e1', fur: '#c8622a', top: 'none', top_color: '#2f3b52', bottom: 'none', bottom_color: '#232a3a', shoes: 'none', shoes_color: '#e6e6e6', hat: 'none', hat_color: '#b91c1c' }
const CLOTHES = [['top', 'Top', [['none', 'None'], ['tee', 'T-shirt'], ['shirt', 'Long sleeves'], ['hoodie', 'Hoodie']]], ['bottom', 'Bottoms', [['none', 'None'], ['shorts', 'Shorts'], ['pants', 'Pants']]], ['shoes', 'Shoes', [['none', 'None'], ['shoes', 'Shoes']]], ['hat', 'Hat', [['none', 'None'], ['cap', 'Cap'], ['beanie', 'Beanie']]]]

export function CharacterSection({ Section, settings, save }) {
  const who = settings.character || 'hologram'
  const look = { ...LOOK_DEFAULTS, ...(settings.character_look || {}) }
  const [stamp, setStamp] = useState(0)
  useEffect(() => { setStamp((s) => s + 1) }, [JSON.stringify(look), who])
  const change = (changes) => save({ character_look: { ...look, ...changes } })
  const whoButtons = [['hologram', 'Hologram'], ['fox', 'Fox'], ['bars', 'Just the voice bars']]
  return (
    <Section title="Your character" hint="Who shows up when you talk to the AI, and who taps things for the AI: it climbs over to what it can reach, and the AI's cursor does the rest. Pick it up and drop it, and it falls onto whatever's below, even a text box or a row in a list. With just the bars, nothing walks around. The fox here is a small moving version of your big one, in the same colors. The big one's 1.6 million hairs take minutes to draw for each frame, so it can't run live.">
      <div className="mb-3 flex flex-wrap gap-1.5">
        {whoButtons.map(([id, label]) => (
          <button key={id} onClick={() => save({ character: id })} className={`rounded-lg border px-3 py-1.5 text-sm ${who === id ? 'border-accent bg-accent/10' : 'border-zinc-200 dark:border-zinc-800'}`}>{label}</button>
        ))}
      </div>
      {who !== 'bars' && (
        <div className="flex flex-wrap gap-4">
          <img alt={`How your ${who} looks`} src={`/api/character/preview?v=${stamp}`} className="h-52 w-40 shrink-0 rounded-lg bg-zinc-900 object-contain" />
          <div className="min-w-48 flex-1 space-y-2 text-sm">
            <label className="flex items-center gap-2">Size
              <input type="range" aria-label="Character size" min="0.5" max="2.5" step="0.1" value={look.size} onChange={(e) => change({ size: Number(e.target.value) })} className="flex-1" />
              <span className="w-9 text-xs text-zinc-500">{Math.round(look.size * 100)}%</span>
            </label>
            <label className="flex items-center gap-2">
              <input type="color" aria-label={who === 'fox' ? 'Fur color' : 'Hologram color'} value={who === 'fox' ? look.fur : look.color} onChange={(e) => change(who === 'fox' ? { fur: e.target.value } : { color: e.target.value })} className="h-6 w-8 rounded" />
              {who === 'fox' ? 'Fur color' : 'Hologram color'}
            </label>
            {CLOTHES.map(([key, label, options]) => (
              <div key={key} className="flex items-center gap-2">
                <label className="flex flex-1 items-center gap-2">{label}
                  <select className={`${input} flex-1`} aria-label={label} value={look[key]} onChange={(e) => change({ [key]: e.target.value })}>
                    {options.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                  </select>
                </label>
                <input type="color" aria-label={`${label} color`} disabled={look[key] === 'none'} value={look[`${key}_color`]} onChange={(e) => change({ [`${key}_color`]: e.target.value })} className="h-6 w-8 rounded disabled:opacity-30" />
              </div>
            ))}
          </div>
        </div>
      )}
    </Section>
  )
}

// -- Settings: the firewall -------------------------------------------------------------------------
export function FirewallSection({ Section }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [address, setAddress] = useState('')
  const load = () => ask('/api/firewall').then(setData).catch((e) => setError(e.message))
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t) }, [])
  const change = async (body) => {
    setError(null)
    try { setData(await ask('/api/firewall', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })) } catch (e) { setError(e.message) }
  }
  return (
    <Section title="Firewall" hint="Only this laptop, your Tailscale devices and your home network can reach the app. Anything else is turned away before it sees a page, and an address that keeps guessing is shut out for 10 minutes.">
      {error && <p className="mb-1 text-xs text-red-600">{error}</p>}
      <label className="mb-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={!!data?.home_network} onChange={(e) => change({ home_network: e.target.checked })} />
        Let devices on my home network connect
      </label>
      <p className="mb-2 text-xs text-zinc-500">{(data?.turned_away || 0).toLocaleString()} requests turned away since the app started</p>
      <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); change({ block: address }); setAddress('') }}>
        <input className={`${input} min-w-40 flex-1`} aria-label="Address to block" placeholder="An address to block, like 192.168.0.20" value={address} onChange={(e) => setAddress(e.target.value)} />
        <button className={btn} disabled={!address.trim()}>Block</button>
      </form>
      {[...(data?.blocked || []).map((a) => ({ address: a, note: 'blocked by you' })), ...(data?.shut_out || []).map((s) => ({ address: s.address, note: `shut out for ${s.minutes} more min` }))].map((row) => (
        <div key={row.address} className="mt-1.5 flex items-center gap-2 text-sm">
          <b className="font-medium">{row.address}</b><span className="flex-1 text-xs text-zinc-500">{row.note}</span>
          <button className={btn} onClick={() => change({ unblock: row.address })}>Let back in</button>
        </div>
      ))}
      {data?.log?.length > 0 && (
        <details className="mt-2 text-xs text-zinc-500">
          <summary className="cursor-pointer">Recently turned away</summary>
          <ul className="mt-1 space-y-0.5">{data.log.map((l, i) => <li key={i}>{new Date(l.at * 1000).toLocaleString()} · {l.address} · {l.why}{l.count > 1 ? ` (${l.count} times)` : ''}</li>)}</ul>
        </details>
      )}
    </Section>
  )
}

// -- Settings: this computer as a server for someone else's app ---------------------------------------
function serverGuide(base, key) {
  return `This app uses a private AI server with an OpenAI-compatible API.

Base URL: ${base}
API key: ${key || 'PUT_THE_KEY_HERE'}
Model name: shared-canvas

Keep the key out of anything people can read, like a public website's code or a public repository.
Text only. Replies stream. Limits: 2 requests at a time and 60 a minute per key, up to 4096 reply tokens each.

JavaScript:
const r = await fetch("${base}/chat/completions", {
  method: "POST",
  headers: { "Content-Type": "application/json", "Authorization": "Bearer " + API_KEY },
  body: JSON.stringify({ model: "shared-canvas", messages: [{ role: "user", content: "Hello" }] }),
});
const data = await r.json();
console.log(data.choices[0].message.content);

Python, with the openai library:
from openai import OpenAI
client = OpenAI(base_url="${base}", api_key=API_KEY)
reply = client.chat.completions.create(model="shared-canvas", messages=[{"role": "user", "content": "Hello"}])
print(reply.choices[0].message.content)

Saving data: each key has its own private storage of JSON items, 1 MB each and 100 MB in all.
PUT ${base}/store/NAME with JSON as the body saves it. GET ${base}/store/NAME reads it. DELETE ${base}/store/NAME removes it. GET ${base}/store lists the names.

Errors come back as { "error": { "message": "..." } }. Handle these: 401 wrong key, 429 too many requests or out of tokens for today, 503 the server is off or busy, so try again later. The server runs on someone's laptop, so it won't always be on.`
}

export function AppServerSection({ Section }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [name, setName] = useState('')
  const [made, setMade] = useState(null)
  const [copied, setCopied] = useState(false)
  const load = () => ask('/api/app_server').then(setData).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  const send = (path, options) => ask(path, { headers: { 'Content-Type': 'application/json' }, ...options })
  const act = async (work) => { setError(null); try { await work() } catch (e) { setError(e.message) } load() }
  const base = data?.addresses?.[0]?.url || ''
  async function copy() {
    await navigator.clipboard.writeText(serverGuide(base, made?.key))
    setCopied(true)
    setTimeout(() => setCopied(false), 2500)
  }
  return (
    <Section title="Server for someone's app" hint="Lets an app someone's building use your AI models and keep a little data here. A key can't reach your files, chats, tools or computer control, or any paid cloud model. It only works while this laptop is on.">
      {error && <p className="mb-1 text-xs text-red-600">{error}</p>}
      <label className="mb-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={!!data?.on} onChange={(e) => act(() => send('/api/app_server', { method: 'POST', body: JSON.stringify({ on: e.target.checked }) }))} />
        Turn the server on
      </label>
      {data?.addresses?.map((a) => <p key={a.url} className="text-xs text-zinc-500">{a.label}: <b className="select-all break-all">{a.url}</b></p>)}
      <form className="mt-2 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); act(async () => { setMade(await send('/api/app_server/keys', { method: 'POST', body: JSON.stringify({ name }) })); setName('') }) }}>
        <input className={`${input} min-w-40 flex-1`} aria-label="Whose app is this key for?" placeholder="Whose app is this for?" value={name} onChange={(e) => setName(e.target.value)} />
        <button className={primary} disabled={!name.trim()}>Make a key</button>
      </form>
      {made && (
        <div className="mt-2 rounded-md bg-zinc-100 p-2 text-xs dark:bg-zinc-800">
          The key for {made.name}. It only shows this once, so copy it now, and send it privately.
          <code className="mt-1 block select-all break-all rounded bg-black/20 p-1.5 font-mono">{made.key}</code>
        </div>
      )}
      <button type="button" className={`${btn} mt-2`} disabled={!base} onClick={copy}>{copied ? 'Copied' : made ? 'Copy instructions with this key' : 'Copy instructions for his Claude'}</button>
      <ul className="mt-2 space-y-1.5 text-sm">
        {data?.keys.map((k) => (
          <li key={k.id} className="flex flex-wrap items-center gap-2 rounded-lg border border-zinc-200 p-2 dark:border-zinc-800">
            <b className="font-medium">{k.name}</b>
            <span className="min-w-0 flex-1 text-xs text-zinc-500">{k.starts}… · {k.used_today.toLocaleString()} of {k.daily_tokens.toLocaleString()} tokens today · {k.requests.toLocaleString()} requests · {k.stored_mb} MB saved</span>
            <button className={`${btn} text-red-600`} onClick={() => { if (window.confirm(`Remove ${k.name}'s key, and everything saved with it? Their app stops working here.`)) act(() => send(`/api/app_server/keys/${k.id}`, { method: 'DELETE' })) }}>Remove</button>
          </li>
        ))}
      </ul>
    </Section>
  )
}

// -- Settings: your devices, from anywhere ---------------------------------------------------------
function CodeCard({ title, about, make, button }) {
  const [code, setCode] = useState(null)
  const [left, setLeft] = useState(0)
  const [error, setError] = useState(null)
  useEffect(() => {
    if (!left) return undefined
    const timer = setTimeout(() => { if (left === 1) setCode(null); setLeft(left - 1) }, 1000)
    return () => clearTimeout(timer)
  }, [left])
  async function start() {
    setError(null)
    try {
      const made = await ask(make, { method: 'POST' })
      setCode(made)
      setLeft(made.seconds)
    } catch (e) { setError(e.message) }
  }
  return (
    <div className="flex gap-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
      {code
        ? <div className="w-44 shrink-0 overflow-hidden rounded bg-white [&>svg]:h-auto [&>svg]:w-full" role="img" aria-label={`Code to scan: ${title}`} dangerouslySetInnerHTML={{ __html: code.svg }} />
        : <button type="button" className="grid h-32 w-32 shrink-0 place-items-center rounded-lg border border-dashed border-zinc-400 p-2 text-sm font-medium hover:border-accent" onClick={start}>{button}</button>}
      <div className="min-w-0 text-xs">
        <b className="text-sm">{title}</b>
        <p className="my-1 text-zinc-500">{about}</p>
        {code && <p className="tabular-nums text-zinc-500">Works once, for {left >= 60 ? `${Math.ceil(left / 60)} min` : `${left} s`}.{code.code ? <> Or type <code>{code.code}</code> at <code className="break-all">{code.server}</code>.</> : ''}</p>}
        {error && <p className="text-red-600">{error}</p>}
      </div>
    </div>
  )
}

// Without this, a laptop left at home falls asleep after a few minutes, and then nothing can reach it.
function StayOn() {
  const on = useStore((s) => s.settings?.stay_on)
  const set = async (value) => {
    const r = await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ stay_on: value }) })
    if (r.ok) useStore.setState((s) => ({ settings: { ...s.settings, stay_on: value } }))
  }
  return (
    <label className="mb-3 flex items-start gap-2 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
      <input type="checkbox" className="mt-1" checked={!!on} onChange={(e) => set(e.target.checked)} />
      <span>
        <b>Keep this laptop on as a server</b>
        <span className="block text-xs text-zinc-500">So your phone can use the AI and the tools from anywhere, even with this window closed and the lid down. The screen still turns off. It uses more battery: leave it plugged in, and not in a bag.</span>
      </span>
    </label>
  )
}

export function RemoteSection({ Section }) {
  const [info, setInfo] = useState(null)
  const [key, setKey] = useState('')
  const [hasKey, setHasKey] = useState(false)
  const [note, setNote] = useState(null)
  useEffect(() => {
    let stopped = false
    const load = () => ask('/api/remote').then((d) => { if (!stopped) setInfo(d) }).catch(() => {})
    load()
    const timer = setInterval(load, 8000)
    ask('/api/remote/device_key').then((d) => { if (!stopped) setHasKey(d.has_key) }).catch(() => {})
    return () => { stopped = true; clearInterval(timer) }
  }, [])
  async function saveKey(e) {
    e.preventDefault()
    setNote(null)
    try {
      const d = await ask('/api/remote/device_key', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) })
      setHasKey(d.has_key)
      setKey('')
      setNote(d.has_key ? 'Saved. Type it in a device, in place of a code.' : 'Your key is removed.')
    } catch (err) { setNote(err.message) }
  }
  const online = info?.peers?.filter((p) => p.online) || []
  return (
    <Section title="Your devices, from anywhere" hint="With Tailscale, your own devices reach this computer from any network, privately. Nothing is on the open internet, and only devices on your Tailscale account can get in.">
      {info && !info.installed && <p className="mb-2 text-sm">Tailscale isn't installed. <a className="text-accent underline" href={info.install_url} target="_blank" rel="noreferrer">Get it here</a>, sign in, then do the same on your phone.</p>}
      {info?.installed && !info.connected && (
        <p className="mb-2 text-sm">Tailscale isn't connected. Open it from the tray near your clock and sign in.{info.login_url && <> <a className="text-accent underline" href={info.login_url} target="_blank" rel="noreferrer">Sign in here</a>.</>}</p>
      )}
      {info?.connected && (
        <div className="mb-3 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
          <div><span className="text-emerald-600">●</span> Connected as <b>{info.name}</b></div>
          <a className="break-all text-accent underline" href={`${info.address}/mobile`} target="_blank" rel="noreferrer">{info.address}/mobile</a>
          <div className="mt-1 text-xs text-zinc-500">
            {info.peers.length ? <>Your devices: {info.peers.map((p) => `${p.online ? '🟢' : '⚪'} ${p.name}`).join('   ')}</> : <>No other devices yet. <a className="underline" href={info.phone_url} target="_blank" rel="noreferrer">Get Tailscale on your phone</a> and sign in to the same account.</>}
            {online.length > 0 && <> This address always stays the same.</>}
          </div>
        </div>
      )}
      <StayOn />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <CodeCard title="Sign in on your phone" about="Scan it, and your phone is signed in as you, with no password to type. Anyone who sees this code can do the same, so don't share it." make="/api/remote/signin" button="Show sign-in code" />
        <CodeCard title="Connect a device" about="Lets the AI use your Android phone, or lets another computer run models for you. It asks on that device first." make="/api/remote/connect" button="Show connect code" />
      </div>
      <form onSubmit={saveKey} className="mt-3 text-xs">
        <label className="mb-1 block font-medium" htmlFor="device-key">Your own connect key {hasKey && <span className="text-emerald-600">(set)</span>}</label>
        <div className="flex gap-2">
          <input id="device-key" type="password" autoComplete="new-password" className={input} placeholder={hasKey ? 'Type a new one, or leave empty to remove it' : 'At least 12 characters, not used anywhere else'} value={key} onChange={(e) => setKey(e.target.value)} />
          <button className={btn} disabled={!key && !hasKey}>{key || !hasKey ? 'Save' : 'Remove'}</button>
        </div>
        <p className="mt-1 text-zinc-500">Type it on a device in place of a code, as many times as you like. {note}</p>
      </form>
    </Section>
  )
}

// -- Settings: every command, and making your own ---------------------------------------------------
export function CommandsSection({ Section }) {
  const [commands, setCommands] = useState([])
  const [form, setForm] = useState({ name: '', prompt: '', about: '' })
  const [idea, setIdea] = useState({ name: '', what: '' })
  const [error, setError] = useState(null)
  const load = () => ask('/api/me/commands').then(setCommands).catch(() => {})
  useEffect(() => {
    load()
    window.addEventListener('commands-changed', load)
    return () => window.removeEventListener('commands-changed', load)
  }, [])
  async function save(e) {
    e.preventDefault()
    setError(null)
    try {
      await ask('/api/me/commands', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(form) })
      setForm({ name: '', prompt: '', about: '' })
      load()
      window.dispatchEvent(new Event('commands-changed'))
    } catch (err) { setError(err.message) }
  }
  function askAI(e) {
    e.preventDefault()
    if (!idea.name.trim() || !idea.what.trim()) return setError('Give it a name and say what you want it to do.')
    send({ type: 'chat', text: `/command ai ${idea.name.trim()} ${idea.what.trim()}` })
    setIdea({ name: '', what: '' })
    useStore.getState().openModal(null)
  }
  async function remove(name) {
    await fetch(`/api/me/commands/${name}`, { method: 'DELETE' })
    load()
    window.dispatchEvent(new Event('commands-changed'))
  }
  const groups = {}
  commands.forEach((c) => { (groups[c.group || 'Your commands'] ||= []).push(c) })
  return (
    <Section title="Slash commands" hint={`Type / in the chat to use these. There are ${commands.length} here. Make your own, and it's just a saved message you can send with one word.`}>
      {error && <p className="mb-2 text-xs text-red-600">{error}</p>}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <form onSubmit={save} className="rounded-lg border border-zinc-200 p-3 text-xs dark:border-zinc-800">
          <b className="text-sm">✍ Write one yourself</b>
          <input className={`${input} mt-2`} placeholder="name, like recap" aria-label="Command name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <textarea className={`${input} mt-2`} rows={3} placeholder="What it sends, like: Summarize this chat in three bullet points. Use $ARGS for words typed after the command." aria-label="What the command sends" value={form.prompt} onChange={(e) => setForm({ ...form, prompt: e.target.value })} />
          <button className={`${primary} mt-2`}>Save command</button>
        </form>
        <form onSubmit={askAI} className="rounded-lg border border-zinc-200 p-3 text-xs dark:border-zinc-800">
          <b className="text-sm">🤖 Let the AI write it</b>
          <input className={`${input} mt-2`} placeholder="name, like fixit" aria-label="Command name for the AI" value={idea.name} onChange={(e) => setIdea({ ...idea, name: e.target.value })} />
          <textarea className={`${input} mt-2`} rows={3} placeholder="What you want it to do, in your own words" aria-label="What the AI's command should do" value={idea.what} onChange={(e) => setIdea({ ...idea, what: e.target.value })} />
          <button className={`${primary} mt-2`}>Ask the AI</button>
        </form>
      </div>
      <details className="mt-3 rounded-lg border border-zinc-200 p-2 text-xs dark:border-zinc-800" open>
        <summary className="cursor-pointer font-medium">See every command</summary>
        <div className="mt-2 max-h-80 space-y-3 overflow-y-auto pr-1">
          {Object.entries(groups).map(([group, list]) => (
            <div key={group}>
              <div className="mb-1 font-semibold uppercase tracking-wide text-zinc-500">{group}</div>
              {list.map((c) => (
                <div key={c.name} className="flex items-baseline gap-2 py-0.5">
                  <code className="shrink-0 font-semibold">/{c.name}{c.hint ? ` ${c.hint}` : ''}</code>
                  <span className="min-w-0 flex-1 text-zinc-500">{c.about}</span>
                  {c.custom && <button type="button" className="text-red-600" aria-label={`Delete /${c.name}`} onClick={() => remove(c.name)}>Delete</button>}
                </div>
              ))}
            </div>
          ))}
        </div>
      </details>
    </Section>
  )
}

// -- Settings: how the AI works through a job ------------------------------------------------------
export function WorkSection({ Section }) {
  const prefs = useStore((s) => s.prefs)
  const change = (body) => jsonPost('/api/me/prefs', body)
  const planMode = prefs?.plan ? 'on' : 'off'
  return (
    <Section title="How the AI works through a job" hint="Plan First shows a draft for your approval. Approved steps are locked. If the task pauses, you can select Continue plan.">
      <label className="flex flex-wrap items-center gap-2 text-sm">
        Steps it can take in one go
        <input type="number" min="0" max="1000" className="w-24 rounded-md border border-zinc-300 bg-white px-2 py-1 text-sm dark:border-zinc-700 dark:bg-zinc-900" defaultValue={prefs?.steps || ''} placeholder="Usual" onBlur={(e) => change({ steps: Number(e.target.value) || 0 })} />
        <span className="text-xs text-zinc-500">Usually 40, or 100 on the computer. Up to 1,000.</span>
      </label>
      <div className="mt-3 flex flex-wrap gap-2">
        {[['on', 'Plan First on'], ['off', 'Plan First off']].map(([id, label]) => (
          <button key={id} type="button" aria-pressed={planMode === id} onClick={() => change({ plan: id === 'on' })}
            className={`rounded-lg border px-3 py-2 text-left text-sm ${planMode === id ? 'border-accent bg-accent/10' : 'border-zinc-200 dark:border-zinc-800'}`}>{label}</button>
        ))}
      </div>
      <label className="mt-3 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={prefs?.compress !== false} onChange={(e) => change({ compress: e.target.checked })} />
        Compressed replies: the AI says the same in far fewer words
      </label>
    </Section>
  )
}

export function MemorySection({ Section }) {
  const prefs = useStore((s) => s.prefs)
  return (
    <Section title="Memory" hint="The AI model is what takes most of your RAM. Low memory gives it a smaller working memory, skips the mini AI, and unloads it after 3 quiet minutes. It loads again when you next send a message.">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" aria-pressed={!!prefs?.low_memory} onClick={() => send({ type: 'chat', text: `/ram ${prefs?.low_memory ? 'normal' : 'low'}` })}
          className={`rounded-lg border px-3 py-2 text-sm ${prefs?.low_memory ? 'border-accent bg-accent/10' : 'border-zinc-200 dark:border-zinc-800'}`}>🪶 Low memory: {prefs?.low_memory ? 'on' : 'off'}</button>
        <button type="button" className={btn} onClick={() => send({ type: 'chat', text: '/ram free' })}>Free memory now</button>
      </div>
    </Section>
  )
}

// -- Finding datasets and retraining a model --------------------------------------------------------
function LossChart({ values }) {
  if (!values?.length) return null
  const top = Math.max(...values), low = Math.min(...values), span = top - low || 1
  const points = values.map((v, i) => `${(i * 300) / Math.max(1, values.length - 1)},${56 - ((v - low) * 52) / span}`).join(' ')
  return (
    <svg viewBox="0 0 300 60" className="mt-1 h-16 w-full text-accent" role="img" aria-label={`Error falling from ${values[0]} to ${values[values.length - 1]}`}>
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
    </svg>
  )
}

// Finding datasets and training: the same screen as on the phone.
export function TrainModal() {
  const openModal = useStore((s) => s.openModal)
  return (
    <Modal title="🧪 Retrain" onClose={() => openModal(null)} wide>
      <iframe title="Models and training" src="/studio?tab=train" className="h-[75vh] w-full rounded-lg" />
    </Modal>
  )
}

import { useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { gradientCss } from './Background.jsx'
import { btn, input, primary } from './Modal.jsx'

const post = (path, body) => fetch(`/api/me/${path}`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})
const START_GRADIENT = { type: 'gradient', shape: 'linear', angle: 135, stops: [{ color: '#1e1b4b', at: 0 }, { color: '#0f766e', at: 100 }] }

// A dial you drag around to rotate the gradient.
function RotationWheel({ angle, onChange }) {
  const wheel = useRef(null)
  function move(e) {
    const box = wheel.current.getBoundingClientRect()
    const deg = Math.atan2(e.clientX - (box.left + box.width / 2), -(e.clientY - (box.top + box.height / 2))) * 180 / Math.PI
    onChange(Math.round((deg + 360) % 360))
  }
  return (
    <div
      ref={wheel}
      role="slider"
      tabIndex={0}
      aria-label="Gradient rotation"
      aria-valuemin={0}
      aria-valuemax={359}
      aria-valuenow={angle}
      onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); move(e) }}
      onPointerMove={(e) => e.buttons && move(e)}
      onKeyDown={(e) => {
        if (e.key === 'ArrowRight' || e.key === 'ArrowUp') onChange((angle + 5) % 360)
        if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') onChange((angle + 355) % 360)
      }}
      className="relative mb-5 h-16 w-16 shrink-0 cursor-grab touch-none rounded-full focus:outline-2 focus:outline-offset-2 focus:outline-accent"
    >
      <svg viewBox="0 0 64 64" className="pointer-events-none h-full w-full" aria-hidden="true">
        <circle cx="32" cy="32" r="29" fill="none" stroke="currentColor" strokeWidth="3" className="text-zinc-400 dark:text-zinc-600" />
        <g transform={`rotate(${angle} 32 32)`} className="text-accent">
          <line x1="32" y1="32" x2="32" y2="10" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
          <circle cx="32" cy="10" r="5" fill="currentColor" />
        </g>
        <circle cx="32" cy="32" r="3" fill="currentColor" className="text-zinc-400 dark:text-zinc-500" />
      </svg>
      <span className="absolute inset-x-0 -bottom-5 text-center text-[11px] tabular-nums text-zinc-500">{angle}°</span>
    </div>
  )
}

export function BackgroundSection({ Section }) {
  const saved = useStore((s) => s.prefs?.background) || { type: 'default' }
  const [bg, setBg] = useState(saved)
  const [error, setError] = useState(null)
  const picker = useRef(null)
  const timer = useRef(null)

  useEffect(() => { setBg(saved) }, [saved])

  // Slow to save while a dial or slider is moving; the preview in this panel updates at once.
  function change(next) {
    setBg(next)
    clearTimeout(timer.current)
    timer.current = setTimeout(async () => {
      const r = await post('prefs', { background: next })
      setError(r.ok ? null : (await r.json()).detail)
    }, 200)
  }

  async function upload(e) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    const body = new FormData()
    body.append('file', file)
    const r = await fetch('/api/me/assets', { method: 'POST', body })
    const data = await r.json()
    if (!r.ok) return setError(data.detail)
    if (data.kind !== 'image' || !data.inline) return setError('Pick a PNG, JPG, WebP or GIF image.')
    change({ type: 'image', asset: data.id, opacity: 100, blur: 0 })
  }

  const choice = (type, label, next) => (
    <button key={type} aria-pressed={bg.type === type} onClick={() => next()}
      className={`rounded-lg border px-3 py-1.5 text-sm ${bg.type === type ? 'border-accent bg-accent/10' : 'border-zinc-200 dark:border-zinc-800'}`}>{label}</button>
  )
  const stop = (i, changes) => change({ ...bg, stops: bg.stops.map((s, j) => (j === i ? { ...s, ...changes } : s)) })

  return (
    <Section title="Background" hint="Yours on every device you sign in on. Text switches between light and dark to stay readable.">
      <div className="flex flex-wrap gap-2">
        {choice('default', 'Default', () => change({ type: 'default' }))}
        {choice('black', 'Solid black', () => change({ type: 'black' }))}
        {choice('white', 'Solid white', () => change({ type: 'white' }))}
        {choice('gradient', 'Gradient', () => change(bg.type === 'gradient' ? bg : START_GRADIENT))}
        {choice('image', 'Image', () => picker.current?.click())}
        <input ref={picker} type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden onChange={upload} />
      </div>
      {bg.type === 'gradient' && (
        <div className="mt-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
          <div className="mb-3 h-14 rounded-md" style={{ background: gradientCss(bg) }} />
          <div className="flex flex-wrap items-start gap-4">
            <RotationWheel angle={bg.angle} onChange={(angle) => change({ ...bg, angle })} />
            <label className="text-xs text-zinc-500">Shape
              <select className={`${input} mt-1 w-28`} value={bg.shape} onChange={(e) => change({ ...bg, shape: e.target.value })}>
                <option value="linear">Linear</option><option value="radial">Radial</option><option value="conic">Conic</option>
              </select>
            </label>
            <div className="min-w-48 flex-1 space-y-1.5">
              {bg.stops.map((s, i) => (
                <div key={i} className="flex items-center gap-2">
                  <input type="color" aria-label={`Color ${i + 1}`} value={s.color} onChange={(e) => stop(i, { color: e.target.value })} className="h-7 w-9 rounded" />
                  <input type="range" aria-label={`Position of color ${i + 1}`} min="0" max="100" value={s.at} onChange={(e) => stop(i, { at: Number(e.target.value) })} className="flex-1" />
                  <span className="w-9 text-right text-xs text-zinc-500">{s.at}%</span>
                  <button className="text-zinc-400 hover:text-red-600 disabled:opacity-30" aria-label={`Remove color ${i + 1}`} disabled={bg.stops.length <= 2}
                    onClick={() => change({ ...bg, stops: bg.stops.filter((_, j) => j !== i) })}>×</button>
                </div>
              ))}
              <button className={btn} disabled={bg.stops.length >= 8} onClick={() => change({ ...bg, stops: [...bg.stops, { color: '#f59e0b', at: 50 }] })}>＋ Color</button>
            </div>
          </div>
        </div>
      )}
      {bg.type === 'image' && (
        <div className="mt-3 flex flex-wrap gap-6 text-xs text-zinc-500">
          <label>Opacity: {bg.opacity}%<input type="range" min="0" max="100" className="ml-2 align-middle" value={bg.opacity} onChange={(e) => change({ ...bg, opacity: Number(e.target.value) })} /></label>
          <label>Blur: {bg.blur}px<input type="range" min="0" max="40" className="ml-2 align-middle" value={bg.blur} onChange={(e) => change({ ...bg, blur: Number(e.target.value) })} /></label>
        </div>
      )}
      {error && <div className="mt-2 text-xs text-red-600">{error}</div>}
    </Section>
  )
}

const money = (n) => `$${Number(n || 0).toFixed(2)}`

export function ClaudeSpendingSection({ Section }) {
  const [usage, setUsage] = useState(null)
  const [form, setForm] = useState(null)
  const [note, setNote] = useState(null)

  useEffect(() => {
    fetch('/api/me/claude').then((r) => r.json()).then((d) => { setUsage(d); setForm(d.limits) }).catch(() => {})
  }, [])

  async function save(e) {
    e.preventDefault()
    const r = await post('claude', form)
    const d = await r.json()
    if (!r.ok) return setNote(d.detail)
    setUsage(d)
    setForm(d.limits)
    setNote('Saved.')
  }
  if (!form) return null

  const field = (key, label) => (
    <label key={key} className="text-xs text-zinc-500">{label}
      <input type="number" min="0" step="any" className={`${input} mt-1`} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
    </label>
  )
  return (
    <Section title="Claude spending" hint="Limits for your paid Claude API key (add the key with the 🔑 button in the header). When a limit is reached Claude stops until the next day or month. 0 means no limit. Each request is estimated before it's sent, so one can run slightly over; set a limit in the Anthropic Console too if you need a hard guarantee.">
      <div className="mb-2 text-xs">
        Today: <b>{money(usage.today.usd)}</b>, {(usage.today.input + usage.today.output).toLocaleString()} tokens · This month: <b>{money(usage.month.usd)}</b>, {(usage.month.input + usage.month.output).toLocaleString()} tokens
      </div>
      <form onSubmit={save}>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
          {field('daily_usd', 'Per day ($)')}
          {field('monthly_usd', 'Per month ($)')}
          {field('daily_tokens', 'Tokens per day')}
          {field('monthly_tokens', 'Tokens per month')}
          {field('max_tokens', 'Tokens per reply')}
        </div>
        <button className={`${primary} mt-2`}>Save limits</button> {note && <span className="ml-2 text-xs text-zinc-500">{note}</span>}
      </form>
    </Section>
  )
}

export function PeopleSection({ Section, save, settings }) {
  const [canAdd, setCanAdd] = useState(null)
  useEffect(() => {
    fetch('/api/me/collective').then((r) => r.json()).then((d) => setCanAdd(d.users_can_add_mcp)).catch(() => {})
  }, [settings.users_can_add_mcp])
  return (
    <Section title="Shortcuts and phone users">
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={settings.capture_hotkey !== false} onChange={(e) => save({ capture_hotkey: e.target.checked })} />
        Use the arrow tool's shortcut (apps can't use those keys while this is on)
      </label>
      <label className="mt-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={!!canAdd} onChange={(e) => save({ users_can_add_mcp: e.target.checked })} />
        Phone users can add their own MCP servers
      </label>
      <p className="mt-1 text-xs text-zinc-500">An MCP server is a program that runs on this PC with your Windows account, so anyone who can sign up could run programs here. Only keep this on if you trust everyone who can reach the sign-up page.</p>
    </Section>
  )
}

// Your picture, shown next to your messages on every device you sign in on.
export function ProfilePictureSection({ Section }) {
  const avatar = useStore((s) => s.prefs?.avatar)
  const [error, setError] = useState(null)
  const pick = useRef(null)

  async function upload(e) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setError(null)
    const body = new FormData()
    body.append('file', file)
    const r = await fetch('/api/me/avatar', { method: 'POST', body }).catch(() => null)
    if (!r?.ok) setError(r ? (await r.json()).detail : 'The server is not reachable')
  }

  return (
    <Section title="Profile picture" hint="Shown next to your messages. PNG, JPEG, GIF or WebP, up to 3 MB.">
      <div className="flex items-center gap-3">
        {avatar
          ? <img src={`/api/me/avatar?v=${avatar}`} alt="Your profile" className="h-14 w-14 rounded-full object-cover" />
          : <span className="grid h-14 w-14 place-items-center rounded-full bg-zinc-200 text-2xl dark:bg-zinc-800">🙂</span>}
        <button type="button" className={btn} onClick={() => pick.current?.click()}>Upload a picture</button>
        {!!avatar && <button type="button" className={btn} onClick={() => fetch('/api/me/avatar', { method: 'DELETE' })}>Remove</button>}
        <input ref={pick} type="file" accept="image/png,image/jpeg,image/gif,image/webp" hidden onChange={upload} />
      </div>
      {error && <div className="mt-2 text-xs text-red-600">{error}</div>}
    </Section>
  )
}

const grad = (a, b) => ({ type: 'gradient', shape: 'linear', angle: 135, stops: [{ color: a, at: 0 }, { color: b, at: 100 }] })
export const THEMES = [
  { name: 'Standard', accent: '', mode: 'system', background: { type: 'default' } },
  { name: 'Shared Canvas', accent: '#22d3ee', mode: 'dark', background: grad('#030d2e', '#2e1065') },
  { name: 'Midnight', accent: '#818cf8', mode: 'dark', background: grad('#030712', '#1e1b4b') },
  { name: 'Ocean', accent: '#38bdf8', mode: 'dark', background: grad('#082f49', '#0c4a6e') },
  { name: 'Forest', accent: '#34d399', mode: 'dark', background: grad('#022c22', '#14532d') },
  { name: 'Sunset', accent: '#fb923c', mode: 'dark', background: grad('#431407', '#7c2d12') },
  { name: 'Rose', accent: '#fb7185', mode: 'dark', background: grad('#4c0519', '#881337') },
  { name: 'Black', accent: '#a1a1aa', mode: 'dark', background: { type: 'black' } },
  { name: 'Light', accent: '#6d5efc', mode: 'light', background: { type: 'white' } },
]

// Whole looks in one tap, on every device you sign in on. Colors below fine-tune them.
export function ThemeSection({ Section }) {
  const prefs = useStore((s) => s.prefs)
  const save = (changes) => post('prefs', changes)
  return (
    <Section title="Theme" hint="Pick a look, then change the accent color if you like. Yours on every device you sign in on.">
      <div className="flex flex-wrap gap-2">
        {THEMES.map((t) => {
          const swatch = t.background.type === 'gradient' ? gradientCss(t.background) : t.background.type === 'white' ? '#fff' : t.background.type === 'black' ? '#000' : '#27272a'
          return (
            <button key={t.name} type="button" onClick={() => save({ accent: t.accent, mode: t.mode, background: t.background })}
              className="flex items-center gap-2 rounded-lg border border-zinc-200 px-2.5 py-1.5 text-sm hover:border-accent dark:border-zinc-800">
              <span className="relative h-5 w-5 rounded-full border border-zinc-400/40" style={{ background: swatch }}>
                <span className="absolute bottom-0 right-0 h-2 w-2 rounded-full" style={{ background: t.accent || '#6d5efc' }} />
              </span>
              {t.name}
            </button>
          )
        })}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
        <label className="flex items-center gap-2">Accent color
          <input type="color" value={prefs?.accent || '#6d5efc'} onChange={(e) => save({ accent: e.target.value })} className="h-7 w-10 cursor-pointer rounded border-0 bg-transparent" />
        </label>
        <label className="flex items-center gap-2">Light or dark
          <select value={prefs?.mode || 'system'} onChange={(e) => save({ mode: e.target.value })} className={input}>
            <option value="system">Same as Windows</option><option value="dark">Dark</option><option value="light">Light</option>
          </select>
        </label>
      </div>
    </Section>
  )
}

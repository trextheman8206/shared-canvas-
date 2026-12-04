import { useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { send } from '../ws'

const THINKING = [['off', 'Off'], ['low', 'Low'], ['medium', 'Medium'], ['high', 'High'], ['extra', 'Extra'], ['max', 'Max']]
const KIND_LABEL = { html: 'HTML Tool', mcp: 'MCP', api: 'API' }
const pill = 'rounded-md border border-zinc-300 bg-transparent px-1.5 py-0.5 text-xs dark:border-zinc-700 dark:bg-zinc-900'

export function ThinkingNote({ text, open = false }) {
  return (
    <details open={open} className="mb-1 max-w-[90%] rounded-lg border border-violet-200 bg-violet-50/60 px-2.5 py-1 text-xs text-violet-900 dark:border-violet-900 dark:bg-violet-950/40 dark:text-violet-200">
      <summary className="cursor-pointer select-none font-medium">💭 Thinking</summary>
      <div className="mt-1 max-h-60 overflow-y-auto whitespace-pre-wrap leading-snug">{text}</div>
    </details>
  )
}

export function Attachments({ files }) {
  if (!files?.length) return null
  return (
    <div className="mt-1 flex max-w-[90%] flex-wrap gap-1.5">
      {files.map((f) => (
        <span key={f.id} className="flex flex-col gap-1">
          {f.kind === 'image' && f.inline && <img src={`${f.url}?inline=1`} alt={f.name} className="max-h-40 rounded-lg border border-zinc-200 dark:border-zinc-800" />}
          {f.kind === 'video' && f.inline && <video src={`${f.url}?inline=1`} controls className="max-h-48 rounded-lg" />}
          {f.kind === 'audio' && f.inline && <audio src={`${f.url}?inline=1`} controls className="h-8" />}
          <a href={f.url} download className="rounded-md border border-zinc-300 px-2 py-0.5 text-xs text-accent hover:bg-accent/10 dark:border-zinc-700">⬇ {f.name}</a>
        </span>
      ))}
    </div>
  )
}

// The row above the message box: which tool to use, how hard to think, plan first, attach files.
export function ComposerOptions({ tool, onTool, attached, onAttached }) {
  const prefs = useStore((s) => s.prefs)
  const toolsVersion = useStore((s) => s.tools)
  const [items, setItems] = useState([])
  const [error, setError] = useState(null)
  const picker = useRef(null)

  useEffect(() => {
    fetch('/api/me/collective').then((r) => r.json()).then((d) => setItems(d.items.filter((i) => i.usable))).catch(() => {})
  }, [toolsVersion])

  async function setPref(key, value) {
    const previous = useStore.getState().prefs
    useStore.setState({ prefs: { ...previous, [key]: value } })
    try {
      const response = await fetch('/api/me/prefs', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ [key]: value }),
      })
      if (!response.ok) throw new Error('Could not save the chat setting.')
    } catch {
      const current = useStore.getState().prefs
      if (current[key] === value) useStore.setState({ prefs: { ...current, [key]: previous[key] } })
      setError('Could not save the chat setting.')
    }
  }

  async function attach(e) {
    const files = [...e.target.files]
    e.target.value = ''
    setError(null)
    for (const file of files) {
      const body = new FormData()
      body.append('file', file)
      const r = await fetch('/api/me/assets', { method: 'POST', body })
      const data = await r.json()
      if (!r.ok) return setError(data.detail || 'Upload failed')
      onAttached((now) => [...now, data])
    }
  }

  return (
    <div className="border-t border-zinc-200 px-3 pt-2 dark:border-zinc-800">
      <div className="flex flex-wrap items-center gap-1.5">
        <label className="flex items-center gap-1 text-xs text-zinc-500">🧩
          <select aria-label="Tool to use" className={`${pill} max-w-36`} value={tool} onChange={(e) => onTool(e.target.value)}>
            <option value="">Any tool</option>
            {items.map((i) => <option key={i.id} value={i.id}>[{KIND_LABEL[i.kind]}] {i.name}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1 text-xs text-zinc-500">💭
          <select aria-label="Thinking level" className={pill} value={prefs.thinking} onChange={(e) => setPref('thinking', e.target.value)}>
            {THINKING.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </label>
        <button type="button" aria-pressed={!!prefs.plan} title="Think at the selected level, then show the plan for your approval before starting"
          className={`${pill} ${prefs.plan ? 'border-accent bg-accent/10 text-accent' : ''}`} onClick={() => setPref('plan', !prefs.plan)}>
          📝 Plan first
        </button>
        <button type="button" className={pill} onClick={() => picker.current?.click()}>📎 Attach</button>
        <input ref={picker} type="file" multiple hidden onChange={attach} />
      </div>
      {attached.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-1">
          {attached.map((a) => (
            <span key={a.id} className="flex items-center gap-1 rounded-full bg-accent/10 px-2 py-0.5 text-xs">
              {a.name}
              <button type="button" aria-label={`Remove ${a.name}`} onClick={() => onAttached(attached.filter((x) => x.id !== a.id))}>×</button>
            </span>
          ))}
        </div>
      )}
      {error && <div className="mt-1 text-xs text-red-600">{error}</div>}
    </div>
  )
}

export function QuestionCards() {
  const questions = useStore((s) => s.questions)
  const chat = useStore((s) => s.chats.active)
  const current = questions.filter((question) => question.chat_id === chat)
  if (!current.length) return null
  return (
    <div className="max-h-[50%] shrink-0 space-y-2 overflow-y-auto border-t border-zinc-200 p-3 dark:border-zinc-800">
      {current.map((question) => <QuestionCard key={question.id} question={question} />)}
    </div>
  )
}

function QuestionCard({ question }) {
  const [draft, setDraft] = useState('')
  const [error, setError] = useState('')
  const connected = useStore((s) => s.connected)
  const title = `question-${question.id}`
  function answer(response) {
    setError(send({ type: 'question_response', id: question.id, ...response }) ? '' : 'Reconnecting. Your answer is still here.')
  }
  return (
    <form aria-labelledby={title} onSubmit={(event) => { event.preventDefault(); if (draft.trim()) answer({ text: draft }) }}
      className="space-y-2 rounded-lg border border-accent/40 bg-accent/5 p-3 text-sm">
      <p className="text-xs font-semibold text-zinc-500 dark:text-zinc-400">Question for you</p>
      <h3 id={title} className="break-words font-medium">{question.question}</h3>
      {question.options.length > 0 && (
        <ol className="space-y-1">
          {question.options.map(({ label, description }, index) => (
            <li key={label}>
              <button type="button" onClick={() => answer({ choice: index })} disabled={!connected}
                className="flex w-full gap-2 rounded-md border border-zinc-300 px-2 py-1.5 text-left hover:border-accent hover:bg-accent/10 disabled:opacity-50 dark:border-zinc-700">
                <span className="shrink-0 text-zinc-500">{index + 1}.</span>
                <span className="min-w-0 break-words"><span className="block font-medium">{label}</span>
                  {description && <span className="block text-xs text-zinc-500 dark:text-zinc-400">{description}</span>}</span>
              </button>
            </li>
          ))}
        </ol>
      )}
      <div className="flex flex-wrap gap-2">
        <input aria-label="Your answer" placeholder={question.options.length ? 'Or type your own answer' : 'Type your answer'}
          value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={2000}
          className="min-w-[9rem] flex-1 rounded border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-900" />
        <button type="submit" disabled={!connected || !draft.trim()} className="rounded-md bg-accent px-3 py-1 text-white disabled:opacity-50">Use my answer</button>
      </div>
      <button type="button" disabled={!connected} onClick={() => answer({ cancelled: true })}
        className="text-xs text-zinc-500 underline disabled:opacity-50 dark:text-zinc-400">Cancel task</button>
      {error && <p role="alert" className="text-xs text-rose-600 dark:text-rose-300">{error}</p>}
    </form>
  )
}

export function PlanCards() {
  const plans = useStore((s) => s.plans)
  const chat = useStore((s) => s.chats.active)
  const current = plans.filter((plan) => plan.chat_id === chat)
  if (!current.length) return null
  return (
    <div className="max-h-[60%] shrink-0 space-y-2 overflow-y-auto border-t border-zinc-200 p-3 dark:border-zinc-800">
      {current.map((p) => <PlanCard key={p.id} plan={p} />)}
    </div>
  )
}

function PlanCard({ plan }) {
  const [steps, setSteps] = useState(plan.steps)
  const answer = (approved) => send({ type: 'plan_response', id: plan.id, approved, steps })
  const change = (i, value) => setSteps(steps.map((s, j) => (j === i ? value : s)))
  return (
    <div className="rounded-lg border border-accent/40 bg-accent/5 p-3 text-sm">
      <div className="mb-2 font-medium">📝 Here's the plan. Change anything you like, then approve it.</div>
      {plan.thinking && <p className="mb-2 text-xs text-zinc-500 dark:text-zinc-400">Thinking: <span className="capitalize">{plan.thinking}</span> for planning and execution</p>}
      <ol className="space-y-1">
        {steps.map((s, i) => (
          <li key={i} className="flex items-center gap-1.5">
            <span className="w-5 shrink-0 text-right text-xs text-zinc-500">{i + 1}.</span>
            <input aria-label={`Step ${i + 1}`} value={s} onChange={(e) => change(i, e.target.value)}
              className="min-w-0 flex-1 rounded border border-zinc-300 bg-white px-2 py-1 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
            <button aria-label={`Remove step ${i + 1}`} className="text-zinc-400 hover:text-red-600" onClick={() => setSteps(steps.filter((_, j) => j !== i))}>×</button>
          </li>
        ))}
      </ol>
      <div className="mt-2 flex gap-2">
        <button className="rounded-md bg-accent px-3 py-1 text-white disabled:opacity-50" disabled={!steps.some((s) => s.trim())} onClick={() => answer(true)}>Approve and start</button>
        <button className="rounded-md border border-zinc-300 px-2 py-1 dark:border-zinc-700" disabled={steps.length >= 20} onClick={() => setSteps([...steps, ''])}>＋ Step</button>
        <button className="rounded-md border border-zinc-300 px-2 py-1 dark:border-zinc-700" onClick={() => answer(false)}>Cancel</button>
      </div>
    </div>
  )
}

import { LivePlan, LiveTokens } from './TaskPanels.jsx'
import { memo, useDeferredValue, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { send, sendChat } from '../ws'
import { canSpeak, listen, speak, stopSpeaking } from '../voice'
import { loadBugs } from '../bugs'
import Markdown, { CopyButton } from './Markdown.jsx'
import { GmailResults } from './GmailPanel.jsx'
import ChatsBar from './ChatsBar.jsx'
import { Attachments, ComposerOptions, PlanCards, QuestionCards, ThinkingNote } from './ChatExtras.jsx'

function loadPref(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback } catch { return fallback }
}
function savePref(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* private window */ }
}

const STAGE_COLORS = {
  route: 'text-sky-600 dark:text-sky-400',
  fallback: 'text-amber-600 dark:text-amber-400',
  blocked: 'text-rose-600 dark:text-rose-400',
  action: 'text-emerald-600 dark:text-emerald-400',
  thought: 'text-violet-600 dark:text-violet-400',
  interrupt: 'text-amber-600 dark:text-amber-400',
  computer: 'text-fuchsia-600 dark:text-fuchsia-400',
  thinking: 'text-violet-500 dark:text-violet-300',
  memory: 'text-sky-600 dark:text-sky-400',
  model: 'text-sky-600 dark:text-sky-400',
  error: 'text-rose-600 dark:text-rose-400',
}

export default function ChatPane() {
  const messages = useStore((s) => s.messages)
  const saveError = useStore((s) => s.saveError)
  const connected = useStore((s) => s.connected)
  const [sending, setSending] = useState(false)
  const [sendError, setSendError] = useState(null)
  const lastSubmission = useRef(null)
  const pendingSubmission = useRef(false)
  const manifest = useStore((s) => s.manifest)
  const [text, setText] = useState('')
  const composer = useRef(null)
  const [showLog, setShowLog] = useState(true)
  const [mic, setMic] = useState('idle') // idle | listening | transcribing
  const [voiceError, setVoiceError] = useState(null)
  const [speakReplies, setSpeakReplies] = useState(() => loadPref('cw.speakReplies', false))
  const [claude, setClaude] = useState(false)
  const [reviewFirst, setReviewFirst] = useState(() => loadPref('cw.reviewFirst', false))
  const [reviewing, setReviewing] = useState(null)
  const [commands, setCommands] = useState([])
  const [pickedTool, setPickedTool] = useState('')
  const [attached, setAttached] = useState([])
  const liveThinking = useStore((s) => s.liveThinking)
  const busy = useStore((s) => s.agent.status !== 'idle')
  const [talk, setTalk] = useState(false)
  const claudeRef = useRef(false)
  claudeRef.current = claude
  const talkState = useRef({ listening: false, heard: false, quiet: 0, holdUntil: 0 })
  const stopListening = useRef(null)
  const bottom = useRef(null)
  const spokenUpTo = useRef(messages.length)
  const suggestions = manifest?.suggestions || []

  useEffect(() => { bottom.current?.scrollIntoView({ block: 'end' }) }, [messages.length])
  useLayoutEffect(() => {
    const field = composer.current
    if (!field) return
    field.style.height = 'auto'
    if (text) field.style.height = `${field.scrollHeight + 2}px`
  }, [text])

  // Talk mode: listen, send what was said, read the reply aloud, then listen again.
  useEffect(() => {
    if (!talk || !connected) return undefined
    const t = talkState.current
    const timer = setInterval(() => {
      if (t.listening || busy || window.speechSynthesis?.speaking || Date.now() < t.holdUntil) return
      t.listening = true
      t.heard = false
      stopListening.current = listen({
        onPartial: (words) => setText(words),
        onFinal: (words) => {
          t.heard = true
          t.quiet = 0
          t.holdUntil = Date.now() + 1500 // the reply hasn't started yet: don't talk over it
          setText(words)
          sendMessage(words)
        },
        onError: (msg) => { setVoiceError(msg); setTalk(false) },
        onState: (state) => {
          setMic(state)
          if (state !== 'idle') return
          t.listening = false
          if (!t.heard && ++t.quiet >= 8) setTalk(false) // nobody has spoken for about a minute
        },
      })
    }, 400)
    return () => clearInterval(timer)
  }, [talk, busy, connected])

  // Read new assistant replies aloud when that's switched on.
  useEffect(() => {
    const fresh = messages.slice(spokenUpTo.current)
    spokenUpTo.current = messages.length
    const reply = fresh.filter((m) => m.role === 'assistant').pop()
    if ((speakReplies || talk) && reply) speak(reply.text)
  }, [messages, speakReplies, talk])

  function sendMessage(words) {
    if (pendingSubmission.current) return Promise.resolve(false)
    const attachments = attached.map((a) => a.id)
    const { thinking, plan } = useStore.getState().prefs
    const payload = { text: words, ...(claudeRef.current ? { claude: true } : {}), ...(pickedTool ? { tool: pickedTool } : {}),
      thinking, plan, ...(attachments.length ? { attachments } : {}) }
    const fingerprint = JSON.stringify(payload)
    const previous = lastSubmission.current
    const message_id = previous?.fingerprint === fingerprint ? previous.message_id : crypto.randomUUID()
    lastSubmission.current = { fingerprint, message_id }
    pendingSubmission.current = true
    setSending(true); setSendError(null)
    return sendChat({ ...payload, message_id }).then(() => {
      setText((current) => current === words ? '' : current)
      setAttached((current) => current.filter((a) => !attachments.includes(a.id)))
      lastSubmission.current = null
      return true
    }).catch((error) => { setSendError(error.message); setTalk(false); return false }).finally(() => {
      pendingSubmission.current = false; setSending(false)
    })
  }

  useEffect(() => {
    const load = () => fetch('/api/me/commands').then((r) => r.json()).then(setCommands).catch(() => {})
    load()
    window.addEventListener('commands-changed', load)
    return () => window.removeEventListener('commands-changed', load)
  }, [])

  function submit(e) {
    e?.preventDefault()
    if (!text.trim()) return
    if (reviewFirst && !text.trim().startsWith('/')) {
      setReviewing(text)
      setText('')
      return
    }
    sendNow()
  }

  function sendNow() {
    if (!text.trim()) return
    sendMessage(text)
  }

  function toggleReview() {
    setReviewFirst((on) => {
      savePref('cw.reviewFirst', !on)
      return !on
    })
  }

  const word = text.startsWith('/') && !text.includes(' ') ? text.slice(1).toLowerCase() : null
  const matching = word === null ? [] : commands.filter((c) => c.name.startsWith(word))

  function toggleMic() {
    if (mic !== 'idle') return stopListening.current?.()
    setVoiceError(null)
    stopListening.current = listen({
      onPartial: (t) => setText(t),
      onFinal: (t) => { setText(t); sendMessage(t) },
      onError: (msg) => setVoiceError(msg),
      onState: setMic,
    })
  }

  function toggleTalk() {
    if (talk) {
      setTalk(false)
      stopListening.current?.()
      stopSpeaking()
    } else {
      setVoiceError(null)
      talkState.current.quiet = 0
      setTalk(true)
    }
  }

  function toggleSpeak() {
    const next = !speakReplies
    setSpeakReplies(next)
    savePref('cw.speakReplies', next)
    if (!next) stopSpeaking()
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      {saveError && <div role="alert" className="bg-amber-100 px-4 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">{saveError}</div>}
      {(!connected || sendError) && <div role="status" className="bg-amber-100 px-4 py-2 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">{sendError || 'Reconnecting. Your message will stay here until it can be sent.'}</div>}
      <RecordingBanner />
      <ChatsBar />
      <StatusTicker />
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
        {messages.length === 0 && (
          <p className="text-sm text-zinc-500">
            Edit the canvas on the right and chat here at the same time. Try “add Write release notes to doing”,
            then start typing in a card while the agent works.
          </p>
        )}
        {messages.map((m, i) => <Message key={i} {...m} />)}
        {liveThinking && <ThinkingNote text={liveThinking} open />}
        <LiveReply bottom={bottom} />
        <LiveTokens />
        <div ref={bottom} />
      </div>
      <div className="border-t border-zinc-200 dark:border-zinc-800">
        <button
          className="flex w-full items-center justify-between px-4 py-1.5 text-xs font-medium uppercase tracking-wide text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-900"
          onClick={() => setShowLog((v) => !v)}
        >
          Execution log <span>{showLog ? '▾' : '▸'}</span>
        </button>
        {showLog && <ExecutionLog />}
      </div>
      <Approvals />
      <QuestionCards />
      <PlanCards />
      <LivePlan />
      {voiceError && (
        <div className="flex items-start gap-2 border-t border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-300">
          <span className="flex-1">{voiceError}</span>
          <button onClick={() => setVoiceError(null)} aria-label="Dismiss">×</button>
        </div>
      )}
      {suggestions.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-3 pt-2">
          {suggestions.map((s, i) => (
            <button
              key={i}
              type="button"
              onClick={() => { setText(s); sendMessage(s) }}
              className="rounded-full border border-accent/40 bg-accent/5 px-2.5 py-0.5 text-xs text-accent hover:bg-accent/15 transition-colors"
            >
              {s}
            </button>
          ))}
        </div>
      )}
      {reviewing !== null && (
        <div className="border-t border-zinc-200 p-3 dark:border-zinc-800">
          <label className="mb-1 block text-xs font-medium text-zinc-500" htmlFor="review-box">Check this before it goes to the AI</label>
          <textarea
            id="review-box"
            autoFocus
            rows={4}
            value={reviewing}
            onChange={(e) => setReviewing(e.target.value)}
            className="w-full rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm outline-none focus:border-accent dark:border-zinc-700 dark:bg-zinc-900"
          />
          <div className="mt-2 flex gap-2">
            <button type="button" disabled={!reviewing.trim() || sending || !connected} onClick={async () => { if (await sendMessage(reviewing)) setReviewing(null) }}
              className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50">Send it</button>
            <button type="button" onClick={() => { setText(reviewing); setReviewing(null) }}
              className="rounded-md border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700">Back</button>
          </div>
        </div>
      )}
      {matching.length > 0 && (
        <div className="max-h-72 overflow-y-auto border-t border-zinc-200 py-1 text-sm dark:border-zinc-800" role="listbox" aria-label="Commands">
          {matching.map((c) => (
            <button key={c.name} type="button" role="option" aria-selected="false" onClick={() => setText(`/${c.name} `)}
              className="flex w-full items-baseline gap-2 px-3 py-1 text-left hover:bg-zinc-100 dark:hover:bg-zinc-800">
              <b className="shrink-0 font-mono text-xs">/{c.name}</b>
              <span className="min-w-0 truncate text-xs text-zinc-500">{c.about}</span>
            </button>
          ))}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2 px-3 pt-1 text-xs">
        <button type="button" onClick={() => setClaude((v) => !v)} aria-pressed={claude}
          title="Talk to Claude, by typing or with 🗣. Uses your Anthropic API key, so it costs money."
          className={`rounded-full border px-2 py-0.5 ${claude ? 'border-[#d97757] bg-[#d97757] text-white' : 'border-zinc-300 text-zinc-500 dark:border-zinc-700'}`}>
          ✳ Talk to Claude{claude ? ': on' : ''}
        </button>
        <button type="button" onClick={toggleReview} aria-pressed={reviewFirst}
          title="When this is on, Send shows you your message to check and edit first"
          className={`rounded-full border px-2 py-0.5 ${reviewFirst ? 'border-accent bg-accent/10 text-accent' : 'border-zinc-300 text-zinc-500 dark:border-zinc-700'}`}>
          📝 Review before sending{reviewFirst ? ': on' : ''}
        </button>
        {reviewFirst && (
          <button type="button" onClick={sendNow} disabled={!text.trim()} title="Skip the review and send this right now"
            className="rounded-full border border-accent px-2 py-0.5 text-accent disabled:opacity-40">⚡ Send now</button>
        )}
      </div>
      <ComposerOptions tool={pickedTool} onTool={setPickedTool} attached={attached} onAttached={setAttached} />
      <form onSubmit={submit} className="flex items-end gap-2 p-3 pt-1.5">
        <button
          type="button"
          onClick={toggleMic}
          disabled={mic === 'transcribing'}
          title={mic === 'listening' ? 'Stop listening (sends what you said)' : 'Talk to the agent'}
          aria-label={mic === 'listening' ? 'Stop listening' : 'Speak a message'}
          className={`shrink-0 rounded-md border px-2.5 text-base ${mic === 'listening'
            ? 'pulse-dot border-rose-500 bg-rose-500 text-white'
            : 'border-zinc-300 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800'}`}
        >
          {mic === 'transcribing' ? '…' : '🎤'}
        </button>
        <button
          type="button"
          onClick={toggleTalk}
          title={talk ? 'Stop talking with the AI' : 'Talk mode: speak, hear the reply, keep going, hands-free'}
          aria-label={talk ? 'Stop talk mode' : 'Start talk mode'}
          aria-pressed={talk}
          className={`shrink-0 rounded-md border px-2.5 text-base ${talk
            ? 'border-accent bg-accent text-white'
            : 'border-zinc-300 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800'}`}
        >
          🗣
        </button>
        <textarea
          ref={composer}
          rows={1}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              e.currentTarget.form.requestSubmit()
            }
          }}
          placeholder={talk && mic === 'idle' ? 'Talk mode is on' : mic === 'listening' ? 'Listening… speak now' : mic === 'transcribing' ? 'Turning your voice into text…' : 'Message the agent — you can interrupt it anytime'}
          className="max-h-[min(35vh,16rem)] min-w-0 flex-1 resize-none overflow-y-auto rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm outline-none focus:border-accent dark:border-zinc-700 dark:bg-zinc-900"
        />
        {canSpeak() && (
          <button
            type="button"
            onClick={toggleSpeak}
            title={speakReplies ? 'Replies are read aloud — click to mute' : 'Read replies aloud'}
            aria-label={speakReplies ? 'Stop reading replies aloud' : 'Read replies aloud'}
            aria-pressed={speakReplies}
            className={`shrink-0 rounded-md border px-2.5 text-base ${speakReplies
              ? 'border-accent bg-accent/10'
              : 'border-zinc-300 opacity-60 hover:opacity-100 dark:border-zinc-700'}`}
          >
            {speakReplies ? '🔊' : '🔇'}
          </button>
        )}
        <button className="shrink-0 rounded-md bg-accent px-3 py-2 text-sm font-medium text-white disabled:opacity-50" disabled={!text.trim() || sending || !connected}>
          {sending ? 'Sending…' : reviewFirst ? 'Review' : 'Send'}
        </button>
      </form>
    </div>
  )
}

// "Computer control is off" notice: one click turns it on (asking before each action) and re-sends the request.
function EnableComputer({ retry }) {
  const mode = useStore((s) => s.computerMode)
  const [state, setState] = useState('idle') // idle | working | done | error
  async function enable() {
    setState('working')
    const r = await fetch('/api/computer', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'ask' }),
    }).catch(() => null)
    if (!r?.ok) return setState('error')
    setState('done')
    if (retry) send({ type: 'chat', text: retry })
  }
  if (state === 'done' || (mode !== 'off' && state === 'idle')) {
    return <div className="mt-1.5 font-medium">Computer control is on — it asks before each action.</div>
  }
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button
        onClick={enable}
        disabled={state === 'working'}
        className="rounded-md bg-amber-600 px-2.5 py-1 font-medium text-white hover:bg-amber-700 disabled:opacity-60"
      >
        {state === 'working' ? 'Turning on…' : 'Turn on & retry'}
      </button>
      <span className="opacity-80">asks before each action · stop anytime: mouse to the top-left corner</span>
      {state === 'error' && <span className="text-rose-600">Couldn't turn it on — use the header switch.</span>}
    </div>
  )
}

function Approvals() {
  const approvals = useStore((s) => s.approvals)
  if (!approvals.length) return null
  return (
    <div className="max-h-[60%] shrink-0 space-y-2 overflow-y-auto border-t border-zinc-200 p-3 dark:border-zinc-800">
      {approvals.map((a) => <ApprovalCard key={a.id} {...a} />)}
    </div>
  )
}

// One pending computer action. Shows the latest screenshot with a marker where a click will land.
function ApprovalCard({ id, label, args, screenshot, danger }) {
  const respond = (approved) => send({ type: 'approval_response', id, approved })
  const marker = screenshot && args.x != null && args.y != null
  const tone = danger
    ? 'border-red-400 bg-red-50 dark:border-red-700 dark:bg-red-950/60'
    : 'border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/60'
  return (
    <div className={`rounded-lg border p-3 text-sm ${tone}`}>
      <div className={`font-medium ${danger ? 'text-red-800 dark:text-red-200' : 'text-amber-900 dark:text-amber-200'}`}>
        The agent wants to {label}
      </div>
      {danger && <div className="mt-1 text-xs text-red-700 dark:text-red-300">You can restore it from the Recycle Bin.</div>}
      {!screenshot && label === 'take a screenshot' && (
        <div className="mt-1 text-xs text-amber-800 dark:text-amber-300">
          This lets the agent see your screen. There's no preview yet — this screenshot is the first one.
        </div>
      )}
      {screenshot && (
        <div className="relative mt-2 inline-block max-w-full">
          <img
            src={`data:${screenshot.media_type};base64,${screenshot.data}`}
            alt="Latest screenshot of your screen"
            className="block max-h-48 max-w-full rounded border border-amber-200 dark:border-amber-800"
          />
          {marker && (
            <span
              className="absolute h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-red-500 shadow"
              style={{ left: `${(args.x / screenshot.width) * 100}%`, top: `${(args.y / screenshot.height) * 100}%` }}
            />
          )}
        </div>
      )}
      <div className="mt-2 flex gap-2">
        <button className="rounded-md bg-amber-600 px-3 py-1 text-white hover:bg-amber-700" onClick={() => respond(true)}>Allow</button>
        <button className="rounded-md border border-amber-400 px-3 py-1 hover:bg-amber-100 dark:hover:bg-amber-900" onClick={() => respond(false)}>Deny</button>
      </div>
    </div>
  )
}

// The reply being written lives on its own, so each new word doesn't redraw the whole conversation.
function LiveReply({ bottom }) {
  const liveText = useStore((s) => s.liveText)
  const shown = useDeferredValue(liveText) // long replies: words keep arriving even if formatting falls behind
  useEffect(() => { if (liveText) bottom.current?.scrollIntoView({ block: 'end' }) }, [liveText, bottom])
  return shown ? <Message role="assistant" text={shown} /> : null
}

const Message = memo(function Message({ role, text, meta, action, ts, thinking, attachments }) {
  if (role === 'notice') {
    return (
      <div className="whitespace-pre-wrap break-words rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950 dark:text-amber-200">
        {text}
        {action?.kind === 'enable_computer' && <EnableComputer retry={action.retry} />}
        {action?.kind === 'gmail_results' && <GmailResults mail={action.mail} onAsk={(row) => useStore.getState().openGmail(row, action.agent)} />}
        {action?.kind === 'gmail_open' && <button type="button" className="ml-2 underline" onClick={() => useStore.getState().openGmail(null, action.agent)}>Open Gmail assistant</button>}
      </div>
    )
  }
  if (role === 'system') {
    return <div className="rounded-md bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-950 dark:text-rose-300">{text}</div>
  }
  const mine = role === 'user'
  return (
    <div className={`flex flex-col ${mine ? 'items-end' : 'items-start'}`}>
      {!mine && meta?.agent && (
        <span className="mb-0.5 flex items-center gap-1 text-[11px] font-semibold" style={{ color: meta.color }}>
          <span className="h-2 w-2 rounded-full" style={{ background: meta.color }} />{meta.agent}
        </span>
      )}
      {meta?.phase && <span className="mb-0.5 text-xs font-medium text-zinc-500">{meta.phase}</span>}
      {!mine && thinking && <ThinkingNote text={thinking} />}
      <div className="flex max-w-[90%] min-w-0 items-end gap-1.5">
        <div
          className={`min-w-0 rounded-2xl px-3 py-2 text-sm ${
            mine ? 'whitespace-pre-wrap bg-accent text-white' : 'bg-zinc-100 dark:bg-zinc-800'
          }`}
        >
          {mine ? text : <Markdown text={text} />}
        </div>
        {mine && <MyPicture />}
      </div>
      <Attachments files={attachments} />
      <span className="mt-0.5 flex gap-2 text-[10px] text-zinc-400">
        {ts && <span>{new Date(ts).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</span>}
        {meta?.provider && <span>{meta.provider} · {meta.model}</span>}
        {!mine && <CopyButton text={text} className="hover:text-zinc-600 dark:hover:text-zinc-200" />}
      </span>
    </div>
  )
})

function MyPicture() {
  const avatar = useStore((s) => s.prefs?.avatar)
  if (!avatar) return null
  return <img src={`/api/me/avatar?v=${avatar}`} alt="" className="h-7 w-7 shrink-0 rounded-full object-cover" />
}

function BugButton() {
  const count = useStore((s) => s.bugCount)
  const openModal = useStore((s) => s.openModal)
  useEffect(() => { loadBugs() }, [])
  return (
    <button
      className="rounded border border-zinc-300 px-1.5 py-0.5 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
      title="Report a bug"
      aria-label="Report a bug"
      onClick={() => openModal('bugs')}
    >
      🐞{count > 0 && <b className="ml-1 text-rose-600 dark:text-rose-400">{count}</b>}
    </button>
  )
}

function RecordingBanner() {
  const rec = useStore((s) => s.recording)
  const training = useStore((s) => s.training)
  if (!rec?.active && !training?.on) return null
  const label = training?.on ? `Training ${training.agent || 'the agent'}` : 'Showing the agent how'
  const hint = training?.on ? 'Just use your computer — each task (ended by a short pause) becomes a lesson'
    : 'Do the task, then press F9 or Stop'
  return (
    <div className="flex items-center gap-2 bg-red-600 px-4 py-2 text-sm text-white" title={hint}>
      <span className="h-2.5 w-2.5 shrink-0 rounded-full bg-white pulse-dot" />
      <span className="min-w-0 flex-1 leading-tight">
        <b>{label}</b>{rec?.active && <> · {rec.steps} steps · {rec.seconds}s</>}<br />
        <span className="text-xs text-red-100">{hint}</span>
      </span>
      <button className="rounded bg-white px-2 py-0.5 text-xs font-semibold text-red-700"
        onClick={() => fetch(training?.on ? '/api/training/stop' : '/api/record/stop', { method: 'POST' })}>
        {training?.on ? 'Stop training' : 'Stop'}
      </button>
    </div>
  )
}

function StatusTicker() {
  const agent = useStore((s) => s.agent)
  const computerMode = useStore((s) => s.computerMode)
  const recording = useStore((s) => s.recording?.active)
  const last = useStore((s) => s.log[s.log.length - 1])
  const busy = agent.status !== 'idle'
  return (
    <div className="flex items-center gap-2 border-b border-zinc-200 px-4 py-2 text-xs dark:border-zinc-800">
      <span className={`h-2 w-2 shrink-0 rounded-full ${busy ? 'bg-accent pulse-dot' : 'bg-zinc-300 dark:bg-zinc-600'}`} />
      <span className="font-medium capitalize">{agent.status}</span>
      <span className="min-w-0 flex-1 truncate text-zinc-500">
        {busy
          ? (last?.stage === 'thinking' && agent.status === 'thinking' ? last.detail : agent.detail)
          : last ? `${last.stage}: ${last.detail}` : 'Waiting for you'}
      </span>
      {busy && computerMode !== 'off' && !recording && (
        <button
          className="rounded border border-red-300 px-1.5 py-0.5 text-red-700 hover:bg-red-50 dark:border-red-800 dark:text-red-300 dark:hover:bg-red-950"
          title="Pause the agent and show it how to do this yourself — it records you and learns"
          onClick={() => fetch('/api/record/start', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'step-in' }),
          })}
        >
          Step in & teach
        </button>
      )}
      {busy && (
        <button className="rounded border border-zinc-300 px-1.5 py-0.5 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800" onClick={() => send({ type: 'cancel' })}>
          Stop
        </button>
      )}
      <BugButton />
    </div>
  )
}

function ExecutionLog() {
  const log = useStore((s) => s.log)
  const end = useRef(null)
  useEffect(() => { end.current?.scrollIntoView({ block: 'end' }) }, [log.length])
  return (
    <div className="max-h-40 overflow-y-auto px-4 pb-2 font-mono text-[11px] leading-5 max-md:max-h-16">
      {log.length === 0 && <div className="text-zinc-400">No activity yet.</div>}
      {log.map((e, i) => (
        <div key={i} className="flex gap-2">
          <span className="text-zinc-400">{new Date(e.ts * 1000).toLocaleTimeString([], { hour12: false })}</span>
          <span className={`w-16 shrink-0 ${STAGE_COLORS[e.stage] || 'text-zinc-500'}`}>{e.stage}</span>
          <span className="min-w-0 break-words text-zinc-600 dark:text-zinc-300">{e.detail}</span>
        </div>
      ))}
      <div ref={end} />
    </div>
  )
}

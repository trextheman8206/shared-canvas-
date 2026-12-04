import { useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { send } from '../ws'
import { wakeLoop } from '../voice'

// When Settings → Voice → wake words is on: listen hands-free and pass phrases that start with an agent's name
// ("Nova, open Netflix") to the chat. It keeps out of the way: one small dot in the corner, and a few words only when
// it has something to say.
export default function WakeWord() {
  const enabled = useStore((s) => s.settings?.wake_word)
  const names = useStore((s) => s.agents.agents.map((a) => a.name).filter(Boolean).join('|'))
  const [state, setState] = useState(null)
  const [error, setError] = useState(null)
  const [note, setNote] = useState(null)
  const timer = useRef(null)

  useEffect(() => {
    if (!enabled || !names) return undefined
    setError(null)
    const stop = wakeLoop({
      names: names.split('|'),
      onCommand: (text) => {
        send({ type: 'chat', text })
        setNote(`Sent: ${text}`)
        clearTimeout(timer.current)
        timer.current = setTimeout(() => setNote(null), 3500)
      },
      onHeard: () => {},
      onState: setState,
      onError: (msg) => { setError(msg); setState(null) },
    })
    return () => { stop(); setState(null); clearTimeout(timer.current) }
  }, [enabled, names])

  if (!enabled) return null
  const words = error || note || (state === 'waiting' ? "I'm listening…" : null)
  const color = error ? 'bg-red-500' : state === 'hearing' || state === 'waiting' ? 'bg-emerald-500 pulse-dot' : state === 'transcribing' ? 'bg-accent pulse-dot' : 'bg-zinc-400 opacity-50'
  const first = names.split('|')[0] || 'Nova'
  return (
    <div className="pointer-events-none fixed bottom-1.5 left-1.5 z-30 flex max-w-xs items-center gap-1.5" title={`Listening for “${first}, …”. Turn it off in Settings → Voice.`} role="status">
      <span className={`h-2 w-2 shrink-0 rounded-full ${color}`} />
      {words && <span className={`truncate rounded-full px-2 py-0.5 text-[11px] shadow ${error ? 'bg-red-950 text-red-200' : 'bg-zinc-900/90 text-zinc-200'}`}>{words}</span>}
    </div>
  )
}

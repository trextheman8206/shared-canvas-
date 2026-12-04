import { useEffect, useState } from 'react'
import { btn, input, primary } from './Modal.jsx'
import { Badge } from './ToolCollective.jsx'

const call = (path, body) => fetch(`/api/connectors${path}`, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined)

// Every MCP server and API in one list, each labelled with what it is. Paste anything into the box and it sorts itself.
export default function Connectors({ Section, settings, save }) {
  const [data, setData] = useState(null)
  const [text, setText] = useState('')
  const [note, setNote] = useState(null)
  const refresh = () => call('').then((r) => r.json()).then(setData).catch(() => {})
  useEffect(() => { refresh() }, [settings?.mcp_servers])

  const answer = async (r) => {
    const d = await r.json().catch(() => ({}))
    if (!r.ok) { setNote({ bad: true, text: d.detail || 'That didn\'t work.' }); return }
    if (d.names) setNote({ text: `Added ${d.names.join(', ')} as ${d.added === 'api' ? 'an API' : d.names.length > 1 ? 'MCP servers' : 'an MCP server'}.` })
    setData(d)
  }
  const add = async (e) => { e.preventDefault(); if (!text.trim()) return; await answer(await call('', { text })); setText('') }
  const servers = settings.mcp_servers || []
  const flip = (name) => save({ mcp_servers: servers.map((s) => s.name === name ? { ...s, enabled: !s.enabled } : s) })
  const drop = (name) => save({ mcp_servers: servers.filter((s) => s.name !== name) })

  return (
    <Section title="MCP servers and APIs" hint="What gives the AI more tools. Each one says what it is: an MCP server is a program on this laptop, an API is a web address. In “ask” mode every call needs your OK.">
      <div className="space-y-2">
        {(data?.mcp || []).map((s) => (
          <div key={s.name} className="flex flex-wrap items-center gap-2 rounded-lg border border-zinc-200 p-2 text-xs dark:border-zinc-800">
            <Badge kind="mcp" />
            <b className="text-sm">{s.name}</b>
            {s.builtin && <span className="rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] dark:bg-zinc-800">comes with the app</span>}
            <code className="min-w-0 flex-1 truncate text-zinc-500" title={s.detail}>{s.builtin ? s.detail : s.detail}</code>
            <span className={`rounded px-1.5 py-0.5 ${!s.enabled ? 'bg-zinc-100 dark:bg-zinc-800' : /tools|needed/.test(s.status) ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300' : 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300'}`}>{s.status}</span>
            {s.opens && <button className={btn} onClick={() => call('/open', { name: s.name })}>Open {s.name}</button>}
            <button className={btn} onClick={() => (s.builtin ? call('/app', { name: s.name, on: !s.enabled }).then((r) => r.json()).then(setData) : flip(s.name))}>{s.enabled ? 'Turn off' : 'Turn on'}</button>
            {!s.builtin && <button className={`${btn} text-red-600`} onClick={() => drop(s.name)}>Remove</button>}
          </div>
        ))}
        {(data?.api || []).map((a) => (
          <div key={a.id} className="flex flex-wrap items-center gap-2 rounded-lg border border-zinc-200 p-2 text-xs dark:border-zinc-800">
            <Badge kind="api" />
            <b className="text-sm">{a.name}</b>
            <code className="min-w-0 flex-1 truncate text-zinc-500">{a.detail}</code>
            <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300">{a.status}</span>
            <button className={`${btn} text-red-600`} onClick={() => fetch(`/api/me/apis/${a.id}`, { method: 'DELETE' }).then(refresh)}>Remove</button>
          </div>
        ))}
      </div>

      {data?.found?.length > 0 && (
        <div className="mt-3 rounded-lg border border-dashed border-zinc-300 p-2 text-xs dark:border-zinc-700">
          <div className="mb-1 flex items-center justify-between gap-2">
            <span className="font-medium">Found on this laptop, in your other AI apps</span>
            {data.found.length > 1 && <button className={btn} onClick={async () => answer(await call('', { found: ['*'] }))}>Add all</button>}
          </div>
          {data.found.map((f) => (
            <div key={f.name} className="flex items-center gap-2 py-0.5">
              <Badge kind="mcp" /><b>{f.name}</b><span className="text-zinc-500">from {f.found_in}</span>
              <code className="min-w-0 flex-1 truncate text-zinc-500" title={f.detail}>{f.detail}</code>
              <button className={btn} onClick={async () => answer(await call('', { found: [f.name] }))}>Add</button>
            </div>
          ))}
        </div>
      )}

      <form onSubmit={add} className="mt-3 flex flex-wrap gap-2">
        <input className={`${input.replace('w-full ', '')} min-w-64 flex-1`} value={text} onChange={(e) => setText(e.target.value)}
          placeholder="Paste a command (npx -y …), a web address (https://…) or a config: it works out which it is" />
        <button className={primary}>Add</button>
      </form>
      {note && <p className={`mt-1 text-xs ${note.bad ? 'text-red-600' : 'text-zinc-500'}`}>{note.text}</p>}
      <p className="mt-1 text-[11px] text-zinc-500">An API with a key: add it under Browse tools, where the key stays hidden from the AI.</p>
    </Section>
  )
}

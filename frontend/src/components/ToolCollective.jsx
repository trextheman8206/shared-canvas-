import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { send } from '../ws'
import { btn, input, primary } from './Modal.jsx'

const BADGES = {
  html: ['HTML Tool', 'bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-300'],
  mcp: ['MCP', 'bg-violet-100 text-violet-800 dark:bg-violet-950 dark:text-violet-300'],
  api: ['API', 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300'],
}

export function Badge({ kind }) {
  const [label, tone] = BADGES[kind]
  return <span className={`w-fit rounded px-1.5 py-0.5 text-[10px] font-semibold ${tone}`}>[{label}]</span>
}

const post = (path, body) => fetch(`/api/me/${path}`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

// MCP servers and native APIs next to the HTML tools, and who may use each one.
export default function ToolCollective({ query }) {
  const [data, setData] = useState({ items: [], host: true })
  const [error, setError] = useState(null)
  const [api, setApi] = useState({ name: '', kind: 'rest', base_url: '', description: '', headerName: '', headerValue: '', schema: '' })
  const [mcp, setMcp] = useState({ name: '', command: '', args: '' })

  const refresh = () => fetch('/api/me/collective').then((r) => r.json()).then(setData).catch(() => {})
  useEffect(() => { refresh() }, [])

  async function done(response) {
    const body = await response.json().catch(() => ({}))
    if (!response.ok) return setError(body.detail || 'That did not work')
    setError(null)
    refresh()
    return true
  }

  async function addApi(e) {
    e.preventDefault()
    const { headerName, headerValue, ...rest } = api
    const ok = await done(await post('apis', { ...rest, headers: headerName ? { [headerName]: headerValue } : {} }))
    if (ok) setApi({ name: '', kind: 'rest', base_url: '', description: '', headerName: '', headerValue: '', schema: '' })
  }

  async function addMcp(e) {
    e.preventDefault()
    const ok = await done(await post('mcp', { name: mcp.name, command: mcp.command, args: mcp.args }))
    if (ok) setMcp({ name: '', command: '', args: '' })
  }

  const remove = async (item) => {
    const path = item.kind === 'api' ? `apis/${item.ref}` : item.kind === 'mcp'
      ? `mcp/${encodeURIComponent(item.ref)}${item.owner ? `?owner=${item.owner}` : ''}` : `tools/${item.ref}`
    done(await fetch(`/api/me/${path}`, { method: 'DELETE' }))
  }

  const matches = (i) => !query || `${i.name} ${i.description}`.toLowerCase().includes(query)
  const hidden = useStore((s) => s.settings?.hidden_tools) || []
  // An app and its own MCP server (Pen) are one thing, so they're one row.
  const all = data.items.filter((i) => i.kind !== 'html' && !i.owner)
  const servers = Object.fromEntries(all.filter((i) => i.id.startsWith('mcp:')).map((i) => [i.name.toLowerCase(), i]))
  const appOf = (i) => i.id.startsWith('html:') ? i : null
  const mine = all.filter((i) => matches(i) && !hidden.includes(i.id) && !(i.id.startsWith('mcp:') && all.some((a) => a.id === `html:sample-${i.name.toLowerCase()}`)))
    .map((i) => (appOf(i) ? { ...i, server: servers[i.name.toLowerCase()] } : i))
  const openTool = (i) => { send({ type: 'load_tool', tool_id: i.ref }); useStore.getState().openModal(null) }
  const hide = async (i) => {
    if (!window.confirm(`Remove ${i.name} from your tools?${i.server ? ' Its connection for the AI is removed too.' : ' You can bring it back from the tool list.'}`)) return
    if (i.server) await fetch(`/api/me/mcp/${encodeURIComponent(i.server.ref)}`, { method: 'DELETE' })
    const next = [...hidden, i.id]
    const r = await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ hidden_tools: next }) })
    if (r.ok) useStore.setState((s) => ({ settings: { ...s.settings, hidden_tools: next } }))
    refresh()
  }
  const share = async (item, shared) => {
    if (item.app && shared && !window.confirm(`Let users into ${item.name}? It would run on this computer, and ${item.name === 'Obsidian' ? 'they could read and change your notes' : 'they could run code on this computer through it'}. They can use it by hand; their AI still can't.`)) return
    done(await post('share', { kind: item.kind, ref: item.ref, shared }))
  }
  const theirs = data.items.filter((i) => i.owner && matches(i))
  const field = input.replace('w-full ', '')

  return (
    <>
      <h3 className="mb-2 mt-5 text-xs font-semibold uppercase tracking-wide text-zinc-500">Who can use them, and adding more</h3>
      {error && <div className="mb-2 text-xs text-red-600">{error}</div>}
      <div className="space-y-1.5">
        {mine.map((i) => <Row key={i.id} item={i} onRemove={appOf(i) ? hide : remove} onOpen={appOf(i) ? openTool : null}
          onShare={i.ref === 'sample-pen' ? null : (shared) => share(i, shared)} />)}
        {mine.length === 0 && <p className="text-xs text-zinc-400">None yet. Add one below.</p>}
      </div>
      {theirs.length > 0 && (
        <>
          <h3 className="mb-2 mt-5 text-xs font-semibold uppercase tracking-wide text-zinc-500">Added by phone users</h3>
          <p className="mb-2 text-xs text-zinc-500">These only run in that person's own chats, never with your computer.</p>
          <div className="space-y-1.5">{theirs.map((i) => <Row key={`${i.owner}${i.id}`} item={i} onRemove={remove} />)}</div>
        </>
      )}
      <form onSubmit={addApi} className="mt-4 space-y-2 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
        <div className="flex items-center gap-2 text-sm font-medium"><Badge kind="api" /> Add a REST or GraphQL API</div>
        <div className="flex flex-wrap gap-2">
          <input aria-label="API name" className={`${field} w-36`} placeholder="Name" value={api.name} onChange={(e) => setApi({ ...api, name: e.target.value })} />
          <select aria-label="API type" className={field} value={api.kind} onChange={(e) => setApi({ ...api, kind: e.target.value })}>
            <option value="rest">REST</option><option value="graphql">GraphQL</option>
          </select>
          <input aria-label="API address" className={`${field} min-w-48 flex-1`} placeholder="https://api.example.com" value={api.base_url} onChange={(e) => setApi({ ...api, base_url: e.target.value })} />
        </div>
        <input aria-label="What this API does" className={input} placeholder="What it does, so the AI knows when to use it" value={api.description} onChange={(e) => setApi({ ...api, description: e.target.value })} />
        <div className="flex flex-wrap gap-2">
          <input aria-label="Key header name" className={`${field} w-44`} placeholder="Key header, e.g. Authorization" value={api.headerName} onChange={(e) => setApi({ ...api, headerName: e.target.value })} />
          <input aria-label="Key" type="password" autoComplete="off" className={`${field} min-w-48 flex-1`} placeholder="Key (never shown again, and the AI never sees it)" value={api.headerValue} onChange={(e) => setApi({ ...api, headerValue: e.target.value })} />
        </div>
        <textarea aria-label="Schema or notes" className={`${input} min-h-14`} placeholder="Optional: schema or notes on its endpoints" value={api.schema} onChange={(e) => setApi({ ...api, schema: e.target.value })} />
        <button className={primary}>Add API</button>
      </form>
      <form onSubmit={addMcp} className="mt-2 space-y-2 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
        <div className="flex items-center gap-2 text-sm font-medium"><Badge kind="mcp" /> Add an MCP server</div>
        <div className="flex flex-wrap gap-2">
          <input aria-label="MCP name" className={`${field} w-32`} placeholder="Name" value={mcp.name} onChange={(e) => setMcp({ ...mcp, name: e.target.value })} />
          <input aria-label="MCP command" className={`${field} w-36`} placeholder="Command (npx)" value={mcp.command} onChange={(e) => setMcp({ ...mcp, command: e.target.value })} />
          <input aria-label="MCP arguments" className={`${field} min-w-48 flex-1`} placeholder="Arguments" value={mcp.args} onChange={(e) => setMcp({ ...mcp, args: e.target.value })} />
          <button className={primary}>Add server</button>
        </div>
      </form>
    </>
  )
}

function Row({ item, onRemove, onShare, onOpen }) {
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-zinc-200 p-2 text-sm dark:border-zinc-800">
      <span>{item.icon}</span>
      <Badge kind={item.kind} />
      <b className="truncate">{item.name}</b>
      <span className="min-w-0 flex-1 truncate text-xs text-zinc-500">{item.description}</span>
      {onShare && (
        <label className="flex items-center gap-1 text-xs" title={item.kind === 'mcp' ? 'An MCP server may be able to control this PC, so it starts private' : ''}>
          <input type="checkbox" checked={item.shared} onChange={(e) => onShare(e.target.checked)} /> Phone users can use it
        </label>
      )}
      {item.ref === 'sample-pen' && <span className="text-xs text-zinc-500" title="It's signed in as you">Only you</span>}
      {onOpen ? <button className={btn} onClick={() => onOpen(item)}>Open</button>
        : item.launch && <button className={btn} onClick={() => fetch('/api/connectors/open', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: item.name }) })}>Open {item.name}</button>}
      <button className={`${btn} text-red-600`} aria-label={`Remove ${item.name}`} onClick={() => onRemove(item)}>Remove</button>
    </div>
  )
}

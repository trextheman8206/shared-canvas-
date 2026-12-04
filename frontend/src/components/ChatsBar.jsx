import { useEffect, useState } from 'react'
import { useStore } from '../store'

const call = (path, method = 'POST', body) => fetch(`/api/me/${path}`, {
  method, ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
})

const small = 'rounded border border-zinc-300 px-1.5 py-0.5 text-[11px] hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800'

// The current chat's name, and a panel of all your chats: general chats plus folders you make.
// Everything is saved on the laptop, so it's all still here after you close the app.
export default function ChatsBar() {
  const chats = useStore((s) => s.chats)
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [found, setFound] = useState(null)
  const [note, setNote] = useState(null)
  const [newSubchat, setNewSubchat] = useState(false)
  const [subchatTitle, setSubchatTitle] = useState('')
  const [creating, setCreating] = useState(false)
  useEffect(() => {
    if (!search.trim()) { setFound(null); return undefined }
    const timer = setTimeout(() => {
      fetch(`/api/me/chats_search?q=${encodeURIComponent(search)}`).then((r) => r.json()).then(setFound).catch(() => setFound([]))
    }, 220)
    return () => clearTimeout(timer)
  }, [search])
  async function toNotebook(chat) {
    const r = await call(`chats/${chat.id}/to_notebook`)
    setNote(r.ok ? `“${chat.title}” is going into your open notebook.` : (await r.json()).detail)
    setTimeout(() => setNote(null), 4000)
  }
  const current = chats.chats.find((c) => c.id === chats.active)
  const parent = current?.parent && chats.chats.find((c) => c.id === current.parent)
  const byParent = new Map()
  for (const chat of chats.chats) {
    if (!chat.parent) continue
    if (!byParent.has(chat.parent)) byParent.set(chat.parent, [])
    byParent.get(chat.parent).push(chat)
  }

  function selectChat(chat) {
    call(`chats/${chat.id}/open`)
    setOpen(false)
    setNewSubchat(false)
  }

  async function createSubchat(event) {
    event.preventDefault()
    if (!current || creating) return
    setCreating(true)
    setNote(null)
    try {
      const r = await call('chats', 'POST', { parent: current.id, title: subchatTitle })
      if (!r.ok) throw new Error((await r.json()).detail)
      setNewSubchat(false)
      setSubchatTitle('')
      setOpen(false)
    } catch (error) {
      setNote(error.message || 'Could not create the subchat.')
    } finally {
      setCreating(false)
    }
  }

  function rename(chat) {
    const title = prompt('Chat name', chat.title)
    if (title?.trim()) call(`chats/${chat.id}`, 'POST', { title })
  }
  function newFolder() {
    const name = prompt('Folder name')
    if (name?.trim()) call('folders', 'POST', { name })
  }
  function renameFolder(folder) {
    const name = prompt('Folder name', folder.name)
    if (name?.trim()) call(`folders/${folder.id}`, 'POST', { name })
  }

  function Row({ chat }) {
    const active = chat.id === chats.active
    const children = byParent.get(chat.id) || []
    return (
      <div>
      <div className={`group flex items-center gap-1 rounded-md px-2 py-1 text-sm ${active ? 'bg-accent/10' : 'hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
        <button className="min-w-0 flex-1 truncate text-left" onClick={() => selectChat(chat)}>{chat.title}</button>
        {!chat.parent && <select aria-label={`Move ${chat.title}`} className="max-w-20 rounded border border-zinc-300 bg-transparent text-[11px] dark:border-zinc-700 dark:bg-zinc-900"
          value={chat.folder || ''} onChange={(e) => call(`chats/${chat.id}`, 'POST', { folder: e.target.value || null })}>
          <option value="">General</option>
          {chats.folders.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
        </select>}
        {chat.private && <span className="text-[10px] text-amber-600" title="Deleted 24 hours after you last use it">private</span>}
        <button className={small} onClick={() => toNotebook(chat)} title="Add this chat to your notebook">To Notebook</button>
        <button className={small} onClick={() => rename(chat)}>Rename</button>
        <button className={`${small} text-red-600`} aria-label={`Delete ${chat.title}`}
          onClick={() => confirm(`Delete “${chat.title}”?`) && call(`chats/${chat.id}`, 'DELETE')}>×</button>
      </div>
      {!!children.length && <div className="ml-2 border-l border-zinc-300 pl-1 dark:border-zinc-700" aria-label={`Subchats of ${chat.title}`}>
        {children.map((child) => <Row key={child.id} chat={child} />)}
      </div>}
      </div>
    )
  }

  return (
    <div className="relative border-b border-zinc-200 dark:border-zinc-800">
      <div className="flex items-center gap-2 px-3 py-1.5">
        <button className="min-w-0 flex-1 truncate rounded-md px-1.5 py-0.5 text-left text-sm font-medium hover:bg-zinc-100 dark:hover:bg-zinc-800"
          aria-expanded={open} onClick={() => setOpen(!open)}>
          💬 {current?.title || 'Chat'} <span className="text-zinc-400">▾</span>
        </button>
        <button className={small} onClick={() => call('chats')}>＋ New chat</button>
        <button className={small} onClick={() => call('chats', 'POST', { private: true })} title="A throwaway chat: deleted 24 hours after you last use it, and left out of searches">Private</button>
      </div>
      {parent && <button className="block max-w-full truncate px-4 pb-1 text-xs text-zinc-500 underline" onClick={() => selectChat(parent)}>
        Back to {parent.title}
      </button>}
      {open && (
        <div className="absolute inset-x-0 top-full z-20 max-h-96 space-y-3 overflow-y-auto border-b border-zinc-200 bg-white p-3 shadow-lg dark:border-zinc-800 dark:bg-zinc-900">
          <input type="search" aria-label="Search your chats and folders" placeholder="Search your chats and folders" value={search} onChange={(e) => setSearch(e.target.value)}
            className="w-full rounded-md border border-zinc-300 bg-transparent px-2 py-1 text-sm dark:border-zinc-700" />
          {note && <p className="text-xs text-zinc-500" role="status">{note}</p>}
          {current && <button className={small} onClick={() => setNewSubchat(!newSubchat)} aria-expanded={newSubchat}>＋ New subchat</button>}
          {newSubchat && <form className="space-y-2" onSubmit={createSubchat}>
            <p className="text-xs text-zinc-500">Start a separate conversation with recent context from “{current?.title}”.</p>
            <input className="w-full rounded border border-zinc-300 bg-transparent px-2 py-1 text-sm dark:border-zinc-700"
              placeholder="Subchat topic (optional)" aria-label="Subchat topic" value={subchatTitle} maxLength={80} onChange={(e) => setSubchatTitle(e.target.value)} />
            <button className={small} disabled={creating}>Create subchat</button>
          </form>}
          {found && (
            <section>
              <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-zinc-500">{found.length} found</h3>
              {found.map((c) => (
                <button key={c.id} className="block w-full rounded-md px-2 py-1 text-left text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800" onClick={() => { call(`chats/${c.id}/open`); setOpen(false); setSearch('') }}>
                  <span className="block truncate">{c.title}{c.folder && <span className="text-xs text-zinc-500"> · in {c.folder}</span>}</span>
                  {c.snippet && <span className="block truncate text-xs text-zinc-500">…{c.snippet}…</span>}
                </button>
              ))}
            </section>
          )}
          {!found && <>
          <section>
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-zinc-500">General chats</h3>
            {chats.chats.filter((c) => !c.folder && !c.parent).map((c) => <Row key={c.id} chat={c} />)}
          </section>
          {chats.folders.map((f) => (
            <section key={f.id}>
              <div className="mb-1 flex items-center gap-1">
                <h3 className="flex-1 truncate text-xs font-semibold uppercase tracking-wide text-zinc-500">📁 {f.name}</h3>
                <button className={small} onClick={() => call('chats', 'POST', { folder: f.id })}>＋</button>
                <button className={small} onClick={() => renameFolder(f)}>Rename</button>
                <button className={`${small} text-red-600`} title="Deletes the folder only; its chats go back to general chats"
                  onClick={() => confirm(`Delete the folder “${f.name}”? Its chats go back to general chats.`) && call(`folders/${f.id}`, 'DELETE')}>×</button>
              </div>
              {chats.chats.filter((c) => c.folder === f.id && !c.parent).map((c) => <Row key={c.id} chat={c} />)}
            </section>
          ))}
          <button className={small} onClick={newFolder}>＋ New folder</button>
          </>}
        </div>
      )}
    </div>
  )
}

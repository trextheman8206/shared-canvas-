import { useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import { send, toolBus } from '../ws'

const isPlainObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)

// Renders the active tool in a sandboxed iframe (opaque origin: no cookies, no parent DOM, no
// same-origin API access) and bridges its postMessage traffic to the backend WebSocket.
export default function ToolCanvas() {
  const tool = useStore((s) => s.tool)
  const epoch = useStore((s) => s.toolEpoch)
  const frame = useRef(null)
  // What the iframe shows. It stays on the previous tool until the next one has arrived, so
  // switching never flashes an empty canvas; onMessage ignores that old iframe in the meantime.
  const [loaded, setLoaded] = useState(null)
  const [error, setError] = useState(null)
  const [notebookFile, setNotebookFile] = useState(null)

  useEffect(() => {
    setNotebookFile(null)
    if (!tool) {
      setLoaded(null)
      return
    }
    let cancelled = false
    setError(null)
    fetch(`/api/tools/${encodeURIComponent(tool.id)}/html`)
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((text) => {
        if (!cancelled) setLoaded({ toolId: tool.id, epoch, html: text })
      })
      .catch((e) => {
        if (!cancelled) setError(e.message)
      })
    return () => { cancelled = true }
  }, [tool?.id, epoch])

  useEffect(() => {
    const onMessage = (e) => {
      // Only accept messages from our own iframe's window, and only bridge-shaped ones.
      if (!frame.current || e.source !== frame.current.contentWindow) return
      // The canvas store updates before React swaps the keyed iframe. During that short window,
      // an old iframe can still post `ready`; using the store's new tool id would mislabel its
      // old manifest/state as belonging to the newly selected tool.
      const frameToolId = frame.current.dataset.toolId
      const current = useStore.getState()
      if (!frameToolId || frameToolId !== current.tool?.id) return
      if (frame.current.dataset.epoch !== String(current.toolEpoch)) return
      const m = e.data
      if (!isPlainObject(m) || m.__cw !== 1) return
      switch (m.type) {
        case 'ready':
          send({ type: 'tool_ready', tool_id: frameToolId, manifest: m.manifest, state: m.state })
          break
        case 'patch':
          if (isPlainObject(m.patch)) send({
            type: m.source === 'action' ? 'action_patch' : 'human_patch',
            tool_id: frameToolId, patch: m.patch, expected: m.expected, call_id: m.callId,
          })
          break
        case 'focus':
          send({ type: 'focus', id: String(m.id), active: !!m.active })
          break
        case 'action_result':
          send({ type: 'action_result', call_id: m.callId, ok: !!m.ok, result: m.result ?? null, error: m.error })
          break
        case 'event':
          if (frameToolId === 'sample-notebook' && m.name === 'notebook_preview') {
            const asset = m.data?.input
            if (isPlainObject(asset) && typeof asset.id === 'string' && /^[a-f0-9]{12}$/.test(asset.id)) {
              setNotebookFile({ id: asset.id, kind: asset.kind, name: String(asset.name || 'Notebook output').slice(0, 120) })
            }
          } else if (m.data?.text || m.data?.html || m.data?.op) {
            send({ type: 'tool_event', text: m.data.text, name: m.name, html: m.data.html, title: m.data.title, op: m.data.op, url: m.data.url, id: m.data.id, source: m.data.source, input: m.data.input })
          }
          break
      }
    }
    const onBus = (e) => frame.current?.contentWindow?.postMessage({ __cw: 1, ...e.detail }, '*')
    window.addEventListener('message', onMessage)
    toolBus.addEventListener('to-tool', onBus)
    return () => {
      window.removeEventListener('message', onMessage)
      toolBus.removeEventListener('to-tool', onBus)
    }
  }, [])

  if (!tool) return <Empty text="No tool loaded. Pick one or upload an .html tool." />
  if (error) return <Empty text={`Couldn't load tool: ${error}`} />
  if (!loaded) return <Empty text="Loading tool…" />
  return (
    <div className="relative h-full w-full">
      <iframe
        key={`${loaded.toolId}:${loaded.epoch}`}
        data-tool-id={loaded.toolId}
        data-epoch={loaded.epoch}
        ref={frame}
        title={tool.name}
        sandbox="allow-scripts allow-modals allow-forms allow-downloads"
        srcDoc={loaded.html}
        className="h-full w-full border-0 bg-white dark:bg-zinc-900"
      />
      {notebookFile && <NotebookFile key={notebookFile.id} asset={notebookFile} onClose={() => setNotebookFile(null)} />}
    </div>
  )
}

function NotebookFile({ asset, onClose }) {
  const dialog = useRef(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  const url = `/api/me/assets/${asset.id}/file`
  return (
    <dialog ref={dialog} onClose={onClose} aria-label={asset.name}
      className="w-[min(720px,90vw)] rounded-xl border border-zinc-300 bg-white p-4 text-zinc-900 backdrop:bg-black/60 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100">
      <div className="mb-3 flex items-start justify-between gap-2"><h2 className="min-w-0 break-words font-semibold">{asset.name}</h2>
        <button type="button" onClick={() => dialog.current?.close()} className="rounded border px-2 py-1 text-sm">Close</button></div>
      {asset.kind === 'video' && <video src={`${url}?inline=1`} className="max-h-[65vh] w-full" controls preload="metadata" />}
      {asset.kind === 'audio' && <audio src={`${url}?inline=1`} className="w-full" controls preload="metadata" />}
      {asset.kind === 'image' && <img src={`${url}?inline=1`} className="mx-auto max-h-[65vh] max-w-full" alt={asset.name} />}
      <a href={url} download={asset.name} className="mt-3 inline-block text-sm text-accent underline">Download</a>
    </dialog>
  )
}

function Empty({ text }) {
  return <div className="flex h-full items-center justify-center p-6 text-sm text-zinc-500">{text}</div>
}

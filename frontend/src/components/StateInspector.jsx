import { useShallow } from 'zustand/react/shallow'
import { useStore } from '../store'

export default function StateInspector() {
  const { state, version, locks, manifest } = useStore(useShallow((s) => ({ state: s.state, version: s.version, locks: s.locks, manifest: s.manifest })))
  return (
    <div className="h-56 shrink-0 overflow-auto border-t border-zinc-200 bg-zinc-100/60 px-4 py-2 font-mono text-[11px] dark:border-zinc-800 dark:bg-zinc-900/60">
      <div className="mb-1 flex flex-wrap gap-x-4 text-zinc-500">
        <span>version {version}</span>
        <span>{Object.keys(state).length} elements</span>
        <span>
          human locks:{' '}
          {locks.length ? locks.map((l) => <span key={l} className="mr-1 rounded bg-rose-100 px-1 text-rose-700 dark:bg-rose-950 dark:text-rose-300">{l}</span>) : 'none'}
        </span>
        {manifest?.actions && <span>actions: {Object.keys(manifest.actions).join(', ')}</span>}
      </div>
      <pre className="whitespace-pre-wrap break-all text-zinc-700 dark:text-zinc-300">{JSON.stringify(state, null, 2)}</pre>
    </div>
  )
}

import { TrainModal } from './components/TaskPanels.jsx'
import { lazy, Suspense, useState } from 'react'
import Header, { AIButtonsBar } from './components/Header.jsx'
import Background from './components/Background.jsx'
import ExitPrompt from './components/ExitPrompt.jsx'
import ChatPane from './components/ChatPane.jsx'
import ToolCanvas from './components/ToolCanvas.jsx'
import StateInspector from './components/StateInspector.jsx'
import { useStore } from './store'

// Windows you open now and then load when first opened, so the app itself starts faster.
const SettingsModal = lazy(() => import('./components/SettingsModal.jsx'))
const AgentsModal = lazy(() => import('./components/AgentsModal.jsx'))
const MemoryModal = lazy(() => import('./components/MemoryModal.jsx'))
const ToolGallery = lazy(() => import('./components/ToolGallery.jsx'))
const BugModal = lazy(() => import('./components/BugModal.jsx'))
const ModelsModal = lazy(() => import('./components/ModelsModal.jsx'))
const GmailModal = lazy(() => import('./components/GmailWorkspace.jsx').then((module) => ({ default: module.GmailModal })))

const MIN_CHAT = 280
const MAX_CHAT = 760
const clampChat = (width) => Math.min(MAX_CHAT, Math.max(MIN_CHAT, width))

function loadChatLayout() {
  try {
    const saved = JSON.parse(localStorage.getItem('cw.chatLayout'))
    return { width: clampChat(Number(saved?.width) || 400), collapsed: !!saved?.collapsed }
  } catch { return { width: 400, collapsed: false } }
}
function saveChatLayout(layout) {
  try { localStorage.setItem('cw.chatLayout', JSON.stringify(layout)) } catch { /* private window */ }
}

export default function App() {
  const inspectorOpen = useStore((s) => s.inspectorOpen)
  const modal = useStore((s) => s.modal)
  const [chat, setChat] = useState(loadChatLayout)

  function update(next) {
    setChat(next)
    saveChatLayout(next)
  }

  // Pointer capture keeps the drag alive while the pointer crosses the canvas iframe.
  function startDrag(e) {
    e.preventDefault()
    const divider = e.currentTarget
    const left = divider.parentElement.getBoundingClientRect().left
    try { divider.setPointerCapture(e.pointerId) } catch { /* the window listeners still work outside the iframe */ }
    let latest = chat
    const move = (ev) => {
      latest = { width: clampChat(ev.clientX - left), collapsed: false }
      setChat(latest)
    }
    const startX = e.clientX
    const up = (ev) => {
      if (Math.abs(ev.clientX - startX) > 2) move(ev) // a double-click on the divider must not nudge it
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', up)
      saveChatLayout(latest)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', up)
  }

  return (
    <div className="flex h-full flex-col">
      <Suspense fallback={null}>
        {modal === 'agents' && <AgentsModal />}
        {modal === 'memory' && <MemoryModal />}
        {modal === 'gallery' && <ToolGallery />}
        {modal === 'settings' && <SettingsModal />}
        {modal === 'bugs' && <BugModal />}
        {modal === 'models' && <ModelsModal />}
        {modal === 'train' && <TrainModal />}
        {modal === 'gmail' && <GmailModal />}
      </Suspense>
      <ExitPrompt />
      <Background />
      <Header />
      <AIButtonsBar />
      <main className="flex min-h-0 flex-1 flex-col md:flex-row">
        <section
          style={{ '--chat-width': `${chat.width}px` }}
          className={`flex min-h-0 flex-col overflow-hidden border-zinc-200 md:w-[var(--chat-width)] md:shrink-0 dark:border-zinc-800 max-md:h-1/2 max-md:border-b ${chat.collapsed ? 'md:hidden' : ''}`}
        >
          <ChatPane />
        </section>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize chat. Double-click to hide or show it."
          title="Drag to resize chat · double-click to hide or show it"
          onPointerDown={chat.collapsed ? undefined : startDrag}
          onDoubleClick={() => update({ ...chat, collapsed: !chat.collapsed })}
          className="group relative hidden w-1.5 shrink-0 cursor-col-resize touch-none border-r border-zinc-200 hover:bg-accent/30 md:block dark:border-zinc-800"
        >
          {chat.collapsed && (
            <button
              type="button"
              onClick={() => update({ ...chat, collapsed: false })}
              className="absolute left-0 top-2 z-10 rounded-r-md border border-l-0 border-zinc-300 bg-white px-1 py-3 text-xs dark:border-zinc-700 dark:bg-zinc-900"
              aria-label="Show chat"
              title="Show chat"
            >
              ›
            </button>
          )}
        </div>
        <section className="flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="min-h-0 flex-1">
            <ToolCanvas />
          </div>
          {inspectorOpen && <StateInspector />}
        </section>
      </main>
    </div>
  )
}

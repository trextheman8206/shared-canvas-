import { useShallow } from 'zustand/react/shallow'
import { useEffect, useState } from 'react'
import { useStore } from '../store'
import Modal, { btn, input, primary } from './Modal.jsx'
import Connectors from './Connectors.jsx'
import GmailPanel from './GmailPanel.jsx'
import { AppServerSection, CharacterSection, FirewallSection, ShortcutsSection, TokenHistorySection, VoiceSection, CommandsSection, DevicesSection, MemorySection, PhoneSection, RemoteSection, UsersSection, WorkSection } from './TaskPanels.jsx'
import { BackgroundSection, ClaudeSpendingSection, PeopleSection, ProfilePictureSection, ThemeSection } from './SettingsExtras.jsx'

const BORDER_SWATCH = {
  aurora: 'linear-gradient(90deg,#00ffc8,#28aaff,#8c5aff,#ff5ad2,#3cff96)',
  neon: 'linear-gradient(90deg,#ff28c8,#ff5aeb,#be28ff)',
  ocean: 'linear-gradient(90deg,#00bed2,#005ad2,#28e6c8,#003caa)',
  ember: 'linear-gradient(90deg,#ff6400,#ff2814,#ffaf28,#d21e00)',
  matrix: 'linear-gradient(90deg,#00ff5a,#00a037,#82ff96)',
  techno: 'linear-gradient(90deg,#00f0ff,#7000ff,#ff00c8,#00f0ff)',
}

const field = input.replace('w-full ', '')  // inputs that size themselves (Modal's input is full width)

function Section({ title, hint, children }) {
  return (
    <section className="mb-6">
      <h3 className="text-sm font-semibold">{title}</h3>
      {hint && <p className="mb-2 text-xs text-zinc-500">{hint}</p>}
      {children}
    </section>
  )
}

export default function SettingsModal() {
  const { settings, training, aiButtons, tools, openModal } = useStore(useShallow((s) => ({ settings: s.settings, training: s.training, aiButtons: s.aiButtons, tools: s.tools, openModal: s.openModal })))
  const [error, setError] = useState(null)
  const aiTools = tools.filter((t) => t.ai)

  async function save(changes) {
    setError(null)
    const r = await fetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes),
    })
    const data = await r.json()
    if (!r.ok) return setError(data.detail)
    useStore.setState({ settings: { ...settings, ...data } })
  }

  async function toggleTraining() {
    setError(null)
    const r = await fetch(`/api/training/${training.on ? 'stop' : 'start'}`, { method: 'POST' })
    if (!r.ok) setError((await r.json()).detail)
  }

  if (!settings) return null
  return (
    <Modal title="Settings" onClose={() => openModal(null)} wide>
      {error && <div className="mb-4 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{error}</div>}

      <TokenHistorySection Section={Section} />
      <GmailPanel Section={Section} onAsk={useStore.getState().openGmail} showWorkspace={useStore.getState().openGmail} />
      <DevicesSection Section={Section} />
      <UsersSection Section={Section} />
      <FirewallSection Section={Section} />
      <AppServerSection Section={Section} />
      <RemoteSection Section={Section} />
      <PhoneSection Section={Section} />
      <WorkSection Section={Section} />
      <CommandsSection Section={Section} />
      <MemorySection Section={Section} />
      <ProfilePictureSection Section={Section} />
      <ThemeSection Section={Section} />
      <BackgroundSection Section={Section} />
      <ClaudeSpendingSection Section={Section} />
      <PeopleSection Section={Section} save={save} settings={settings} />

      <Section title="Speed" hint="How fast the AI moves the mouse and how long it waits between steps. Most of the time is still the model thinking — a faster model helps most.">
        <div className="flex flex-wrap gap-2">
          {Object.entries(settings.speeds || {}).map(([id, label]) => (
            <button key={id} onClick={() => save({ speed: id })}
              className={`rounded-lg border px-3 py-2 text-left text-sm ${settings.speed === id ? 'border-accent bg-accent/10' : 'border-zinc-200 dark:border-zinc-800'}`}>
              {label}
            </button>
          ))}
        </div>
        <label className="mt-3 flex items-center gap-2 text-xs text-zinc-500">
          Screen elements listed to the model (fewer = faster for local models):
          <input type="number" min="15" max="150" className={`${field} w-20 py-1`} value={settings.max_elements}
            onChange={(e) => save({ max_elements: Number(e.target.value) || 50 })} />
        </label>
      </Section>

      <Section title="Thinking mode" hint="Sets how much reasoning the agent is encouraged to use. Off favors direct, fast actions. Some models control this through their API; others may still think internally.">
        <div className="flex flex-wrap gap-2">
          {Object.entries(settings.thinking_modes || {}).map(([id, label]) => (
            <button key={id} onClick={() => save({ thinking: id })}
              aria-pressed={settings.thinking === id}
              className={`rounded-lg border px-3 py-2 text-left text-sm ${settings.thinking === id ? 'border-accent bg-accent/10' : 'border-zinc-200 dark:border-zinc-800'}`}>
              {label}
            </button>
          ))}
        </div>
      </Section>

      <Section title="Border glow" hint="The light around your screen while the AI is using your computer. Pick one to see it around your screen for a moment.">
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {Object.entries(settings.border_styles || {}).map(([id, label]) => (
            <button key={id} onClick={() => save({ border: id })}
              className={`rounded-lg border p-2 text-left text-xs ${settings.border === id ? 'border-accent ring-1 ring-accent' : 'border-zinc-200 dark:border-zinc-800'}`}>
              <img src={`/api/border/${id}.webp`} alt="" loading="lazy" className="mb-1.5 aspect-video w-full rounded" style={{ background: BORDER_SWATCH[id] }} />
              {label}
            </button>
          ))}
        </div>
      </Section>

      <ShortcutsSection Section={Section} settings={settings} save={save} />
      <VoiceSection Section={Section} settings={settings} save={save} />
      <CharacterSection Section={Section} settings={settings} save={save} />

      <Section title="Training" hint="Press Train, then just use your computer — the active agent watches what you do (no video, nothing but the steps) and every task you do becomes a lesson in its own memory, like “The user showed me how to find his show on Netflix.” Each lesson is also saved as a training example you can use to fine-tune a model later.">
        <button className={training.on ? `${btn} border-red-500 text-red-600` : primary} onClick={toggleTraining}>
          {training.on ? '■ Stop training' : `🎓 Train ${training.agent || 'the agent'}`}
        </button>
        <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
          {(training.agents || []).map((a) => (
            <div key={a.id} className="rounded-lg border border-zinc-200 p-3 text-xs dark:border-zinc-800">
              <div className="mb-1 font-medium text-sm">{a.name}</div>
              <div className="text-zinc-500">{a.lessons} lessons · {a.notes} notes · {a.examples} training examples</div>
              {a.recent.length > 0 && <ul className="mt-2 list-disc space-y-0.5 pl-4 text-zinc-600 dark:text-zinc-300">
                {a.recent.map((r, i) => <li key={i}>{r}</li>)}
              </ul>}
              {a.examples > 0 && <a className="mt-2 inline-block text-accent underline" href={`/api/training/${a.owner}/lessons.jsonl`}>Download training data</a>}
            </div>
          ))}
        </div>
      </Section>

      <Connectors Section={Section} settings={settings} save={save} />

      <Section title="Made by your AI" hint="Buttons and canvas tools your agents created when you asked them to. They live in their own ai_space folder, separate from the app's code.">
        {aiButtons.length === 0 && aiTools.length === 0 && <p className="text-xs text-zinc-400">Nothing yet — try asking “Nova, add a button that opens Netflix and finds my show”.</p>}
        <div className="flex flex-wrap gap-2">
          {aiButtons.map((b) => (
            <span key={b.id} className="flex items-center gap-1.5 rounded-full border border-zinc-200 px-2.5 py-1 text-xs dark:border-zinc-800">
              {b.icon} {b.label}
              <button aria-label={`Remove ${b.label}`} className="text-zinc-400 hover:text-red-600" onClick={() => fetch(`/api/ai_space/buttons/${b.id}`, { method: 'DELETE' })}>×</button>
            </span>
          ))}
          {aiTools.map((t) => (
            <span key={t.id} className="flex items-center gap-1.5 rounded-full border border-dashed border-zinc-300 px-2.5 py-1 text-xs dark:border-zinc-700">
              {t.icon} {t.name} <span className="text-zinc-400">tool</span>
              <button aria-label={`Remove ${t.name}`} className="text-zinc-400 hover:text-red-600" onClick={() => fetch(`/api/ai_space/tools/${t.id}`, { method: 'DELETE' })}>×</button>
            </span>
          ))}
        </div>
      </Section>
    </Modal>
  )
}

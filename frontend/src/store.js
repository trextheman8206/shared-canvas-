import { create } from 'zustand'

// Mirror of the backend's workspace + chat + telemetry. The backend is authoritative; this store
// applies its patches, while the tool iframe applies human edits optimistically on its own.
export const useStore = create((set) => ({
  connected: false,
  clientId: null,
  messages: [],      // {role: 'user'|'assistant'|'system', text, meta?}
  log: [],           // telemetry entries {stage, detail, ts}
  agent: { status: 'idle', detail: '' },
  gateway: null,
  tools: [],
  tool: null,
  manifest: {},
  state: {},
  version: 0,
  locks: [],
  toolEpoch: 0,      // bumps whenever the iframe must be rebuilt
  inspectorOpen: false,
  computerMode: 'off', // 'off' | 'ask' | 'auto'
  approvals: [],       // pending computer actions waiting for the human
  memories: [],        // each agent's lessons and notes ({owner, kind, title, summary, steps, …})
  agents: { active: null, agents: [] },
  recording: { active: false },
  settings: null,      // speed, border, wake word, MCP servers … (see backend/app/settings.py)
  training: { on: false, agents: [] },
  aiButtons: [],       // buttons the local AI added (ai_space/buttons.json)
  chats: { active: null, folders: [], chats: [] }, // saved conversations (general chats and folders)
  contextUsage: null, // token counts for the active chat's latest model request
  prefs: { thinking: 'medium', plan: false, background: { type: 'default' } },
  plans: [],           // plans waiting for the human to approve
  questions: [],
  liveThinking: '',    // the model's reasoning so far this turn
  assets: [],          // this person's files
  modal: null,         // 'agents' | 'memory' | 'gallery' | 'settings' | null
  openModal: (modal) => set({ modal }),
  gmailTarget: null,
  gmailPending: 0,
  openGmail: (gmailTarget = null, gmailAgent = '') => set({ modal: 'gmail', gmailTarget, gmailAgent }),

  toggleInspector: () => set((s) => ({ inspectorOpen: !s.inspectorOpen })),
}))

export function applyPatch(state, patch, replace = false) {
  const next = replace ? {} : { ...state }
  for (const [k, v] of Object.entries(patch)) {
    if (v === null) delete next[k]
    else next[k] = v
  }
  return next
}

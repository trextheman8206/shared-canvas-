import { create } from 'zustand';
import { createJSONStorage, persist, subscribeWithSelector, type StateStorage } from 'zustand/middleware';
import {
  DEFAULT_SETTINGS,
  type AppSettings,
  type BrowserInfo,
  type Clip,
  type Favorite,
  type Folder,
  type ID,
  type Note,
  type PinnedChat,
  type Platform,
  type Profile,
  type PromptHistoryEntry,
  type PromptTemplate,
  type Provider,
  type SlotId,
  type Space,
  type Tab,
  type ViewLifecycle,
} from '@acc/contracts';

export type InternalPage = 'new-session' | 'prompts' | 'notes' | 'settings';
export type PaneContent = { kind: 'tab'; tabId: ID } | { kind: 'page'; page: InternalPage };
export type PaneIndex = 0 | 1;
export type Panes = [PaneContent, PaneContent];
export type DrawerTab = 'composer' | 'notes' | 'clips';
export type NotesScope = 'chat' | 'space' | 'global';

export const NEW_SESSION_PAGE: PaneContent = { kind: 'page', page: 'new-session' };
export const SLOT_OF: Record<PaneIndex, SlotId> = { 0: 'pane-0', 1: 'pane-1' };

/** Live state of a tab's view, fed by main-process events. Never persisted. */
export interface TabRuntime {
  lifecycle: ViewLifecycle | 'none';
  loading: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  snapshotUrl: string | null;
  loadError: { code: number; description: string; url: string; retryInMs: number | null } | null;
  crashed: string | null;
  authBlockedUrl: string | null;
  unresponsive: boolean;
  memoryMB: number | null;
}

export const EMPTY_RUNTIME: TabRuntime = {
  lifecycle: 'none',
  loading: false,
  canGoBack: false,
  canGoForward: false,
  snapshotUrl: null,
  loadError: null,
  crashed: null,
  authBlockedUrl: null,
  unresponsive: false,
  memoryMB: null,
};

export type DialogState =
  | { kind: 'open-url' }
  | { kind: 'new-space' }
  | {
      kind: 'confirm';
      title: string;
      body: string;
      confirmLabel: string;
      danger?: boolean;
      onConfirm: () => void | Promise<void>;
    };

export interface Toast {
  id: number;
  text: string;
  kind: 'info' | 'ok' | 'error';
}

export interface ComposerState {
  draftId: ID;
  body: string;
  templateId: ID | null;
  vars: Record<string, string>;
  target: 'focused' | 'both';
}

export interface AppState {
  ready: boolean;
  platform: Platform;

  /* Data (SQLite is the source of truth; this is the cache) */
  profiles: Profile[];
  providers: Provider[];
  spaces: Space[];
  folders: Folder[];
  tabs: Record<ID, Tab>;
  pinned: PinnedChat[];
  favorites: Favorite[];
  templates: PromptTemplate[];
  history: PromptHistoryEntry[];
  notes: Note[];
  clips: Clip[];
  settings: AppSettings;
  closedTabCount: number;
  /** The Chrome/Edge/Brave that "browser window" mode uses; null when none is installed. */
  browser: BrowserInfo | null;

  /* Layout (persisted) */
  sidebarOpen: boolean;
  drawer: { open: boolean; tab: DrawerTab };
  split: { enabled: boolean; ratio: number };
  panes: Panes;
  focusedPane: PaneIndex;
  activeSpaceId: ID;
  spacePanes: Record<ID, Panes>;
  notesScope: NotesScope;

  /* Runtime */
  runtime: Record<ID, TabRuntime>;
  memory: { liveViews: number; usedMB: number };
  overlay: { snapshots: Partial<Record<SlotId, string | null>>; viewsHidden: boolean };
  /** 'search' runs full-text search over notes, clips, prompts, history, pinned chats and tabs. */
  palette: { open: boolean; mode: 'all' | 'sessions' | 'search'; query: string };
  dialog: DialogState | null;
  toast: Toast | null;
  composer: ComposerState;
  selectedNoteId: ID | null;
  selectedTemplateId: ID | null;
  selectedClipId: ID | null;
  /** A clip saved "with a note": its note field takes focus. */
  clipNoteFocusId: ID | null;
  /** A folder whose name is being edited in the sidebar. */
  renamingFolderId: ID | null;
  /** The shortcut editor is recording a key press: global shortcuts pause. */
  recordingShortcut: boolean;
}

const initialState: AppState = {
  ready: false,
  platform: 'win32',
  profiles: [],
  providers: [],
  spaces: [],
  folders: [],
  tabs: {},
  pinned: [],
  favorites: [],
  templates: [],
  history: [],
  notes: [],
  clips: [],
  settings: DEFAULT_SETTINGS,
  closedTabCount: 0,
  browser: null,
  sidebarOpen: true,
  drawer: { open: false, tab: 'composer' },
  split: { enabled: false, ratio: 0.5 },
  panes: [NEW_SESSION_PAGE, NEW_SESSION_PAGE],
  focusedPane: 0,
  activeSpaceId: '',
  spacePanes: {},
  notesScope: 'chat',
  runtime: {},
  memory: { liveViews: 0, usedMB: 0 },
  overlay: { snapshots: {}, viewsHidden: false },
  palette: { open: false, mode: 'all', query: '' },
  dialog: null,
  toast: null,
  composer: { draftId: 'global', body: '', templateId: null, vars: {}, target: 'focused' },
  selectedNoteId: null,
  selectedTemplateId: null,
  selectedClipId: null,
  clipNoteFocusId: null,
  renamingFolderId: null,
  recordingShortcut: false,
};

/**
 * Layout persistence goes to the SQLite settings table through IPC. Zustand's persist calls
 * setItem on every state change, so writes are debounced and skipped when nothing changed.
 */
function hostStorage(): StateStorage {
  let last = '';
  let timer: ReturnType<typeof setTimeout> | null = null;
  return {
    getItem: async (name) => (window.acc ? window.acc.invoke('ui.get', { key: name }) : null),
    setItem: (name, value) => {
      if (value === last || !window.acc) return;
      last = value;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => void window.acc?.invoke('ui.set', { key: name, value }).catch(() => undefined), 300);
    },
    removeItem: () => undefined,
  };
}

export const useApp = create<AppState>()(
  subscribeWithSelector(
    persist(() => initialState, {
      name: 'acc.ui',
      version: 1,
      storage: createJSONStorage(hostStorage),
      skipHydration: true,
      partialize: (s) => ({
        sidebarOpen: s.sidebarOpen,
        drawer: s.drawer,
        split: s.split,
        panes: s.panes,
        focusedPane: s.focusedPane,
        activeSpaceId: s.activeSpaceId,
        spacePanes: s.spacePanes,
        notesScope: s.notesScope,
      }),
    }),
  ),
);

export const getState = useApp.getState;
export const setState = useApp.setState;

/* ── Selectors & helpers ────────────────────────────────────────────── */

export function runtimeOf(tabId: ID): TabRuntime {
  return getState().runtime[tabId] ?? EMPTY_RUNTIME;
}

export function patchRuntime(tabId: ID, patch: Partial<TabRuntime>): void {
  setState((s) => ({ runtime: { ...s.runtime, [tabId]: { ...(s.runtime[tabId] ?? EMPTY_RUNTIME), ...patch } } }));
}

export function patchTab(tabId: ID, patch: Partial<Tab>): void {
  setState((s) => {
    const cur = s.tabs[tabId];
    return cur ? { tabs: { ...s.tabs, [tabId]: { ...cur, ...patch } } } : {};
  });
}

export function providerById(id: ID): Provider | undefined {
  return getState().providers.find((p) => p.id === id);
}

export function profileById(id: ID): Profile | undefined {
  return getState().profiles.find((p) => p.id === id);
}

const bySortKey = <T extends { sortKey: string }>(a: T, b: T) => (a.sortKey < b.sortKey ? -1 : a.sortKey > b.sortKey ? 1 : 0);

export function tabsInSpace(s: Pick<AppState, 'tabs'>, spaceId: ID): Tab[] {
  return Object.values(s.tabs)
    .filter((t) => t.spaceId === spaceId)
    .sort(bySortKey);
}

export function foldersInSpace(s: Pick<AppState, 'folders'>, spaceId: ID): Folder[] {
  return s.folders.filter((f) => f.spaceId === spaceId).sort(bySortKey);
}

/**
 * Tabs in sidebar order: each folder's tabs (folders in order), then loose tabs.
 * With isibleOnly, tabs inside collapsed folders are left out (Alt+1…9 counts what you see).
 */
export function orderedTabs(s: Pick<AppState, 'tabs' | 'folders'>, spaceId: ID, visibleOnly = false): Tab[] {
  const all = tabsInSpace(s, spaceId);
  const folders = foldersInSpace(s, spaceId);
  const known = new Set(folders.map((f) => f.id));
  const out: Tab[] = [];
  for (const f of folders) {
    if (visibleOnly && f.collapsed) continue;
    out.push(...all.filter((t) => t.folderId === f.id));
  }
  out.push(...all.filter((t) => !t.folderId || !known.has(t.folderId)));
  return out;
}

export function paneTabId(s: Pick<AppState, 'panes'>, i: PaneIndex): ID | null {
  const p = s.panes[i];
  return p.kind === 'tab' ? p.tabId : null;
}

export function visiblePanes(s: Pick<AppState, 'split'>): PaneIndex[] {
  return s.split.enabled ? [0, 1] : [0];
}

export function focusedTab(s: AppState = getState()): Tab | null {
  const id = paneTabId(s, s.focusedPane);
  return id ? (s.tabs[id] ?? null) : null;
}

export function sessionLabel(tab: Tab): string {
  const provider = providerById(tab.providerId);
  const profile = profileById(tab.profileId);
  return `${provider?.name ?? 'Unknown'} — ${profile?.name ?? '?'}`;
}

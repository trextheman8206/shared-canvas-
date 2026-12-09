// Domain model shared by the Electron main process and the shell UI.
// SQLite (main) is the source of truth; these are the shapes that cross IPC.

import { DEFAULT_SHORTCUT_CONFIG, type ShortcutConfig } from './shortcuts';

export type ID = string; // ULID: sortable by creation time
export type EpochMs = number;
export type SortKey = string; // fractional index: reorder without renumbering

/* ── Providers & profiles ─────────────────────────────────────────────── */

/**
 * native: a view inside the app. iframe: web host only. external: a launcher card for the
 * system browser. browser: a real Chrome/Edge app window with its own sign-ins per profile,
 * for sites (Google) that refuse sign-in inside embedded browsers.
 */
export type EmbedMode = 'native' | 'iframe' | 'external' | 'browser';

/** A Chromium browser found on this machine for "browser" mode. */
export interface BrowserInfo {
  name: 'Google Chrome' | 'Microsoft Edge' | 'Brave';
  path: string;
}
export type AuthRestriction = 'google-embedded-signin' | 'user-reported';
export type DispatchMode = 'paste' | 'insertText' | 'disabled';

export interface ProviderCapabilities {
  /** Preferred mode; the effective mode comes from resolveEmbedMode(). */
  embedMode: EmbedMode;
  authRestricted: AuthRestriction | null;
  /** Hosts whose popups may open as in-session child windows (OAuth/SSO). */
  authPopupHosts: string[];
  /** Regex sources: navigation to a matching URL means the provider refused sign-in in this app. */
  authBlockedPatterns: string[];
  /** Regex source with one capture group for the chat id. */
  chatUrlPattern: string | null;
  /** Provider-supported "new chat with prompt" URL with a `{q}` placeholder. Null until verified. */
  promptUrlTemplate: string | null;
  dispatchMode: DispatchMode;
  /** May run under several profiles at once. */
  multiSession: boolean;
}

export interface PreflightResult {
  url: string;
  finalUrl: string;
  status: number | null;
  reachable: boolean;
  xFrameOptions: string | null;
  /** Flattened frame-ancestors sources; null when no policy has the directive. */
  cspFrameAncestors: string[] | null;
  frameable: boolean;
  /** A bot challenge was seen; the result is inconclusive. */
  challenge: boolean;
  /** e.g. 'ECONNREFUSED', 'ENOTFOUND', 'TIMEOUT', 'TLS', or a message. */
  error: string | null;
  checkedAt: EpochMs;
}

export interface Provider {
  id: ID;
  slug: string;
  name: string;
  kind: 'builtin' | 'custom';
  homeUrl: string;
  origin: string;
  color: string;
  iconDataUrl: string | null;
  capabilities: ProviderCapabilities;
  capabilityOverride: Partial<ProviderCapabilities> | null;
  lastPreflight: PreflightResult | null;
  enabled: boolean;
  sortKey: SortKey;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface Profile {
  id: ID;
  name: string;
  color: string;
  /** 'persist:acc-<id>', assigned by main, immutable. */
  partition: string;
  isDefault: boolean;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

/* ── Workspace ────────────────────────────────────────────────────────── */

export interface Space {
  id: ID;
  name: string;
  icon: string;
  color: string;
  defaultProfileId: ID | null;
  sortKey: SortKey;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface Folder {
  id: ID;
  spaceId: ID;
  name: string;
  collapsed: boolean;
  sortKey: SortKey;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

/** One live or hibernatable instance of a session (= provider × profile). */
export interface Tab {
  id: ID;
  spaceId: ID;
  folderId: ID | null;
  providerId: ID;
  profileId: ID;
  /** Own partition 'persist:acc-<profileId>-<providerId>' instead of the profile's shared one. */
  isolated: boolean;
  url: string;
  title: string;
  faviconUrl: string | null;
  pinned: boolean;
  keepAlive: boolean;
  zoomFactor: number;
  snapshotPath: string | null;
  sortKey: SortKey;
  lastActiveAt: EpochMs;
  lastVisibleAt: EpochMs;
  closedAt: EpochMs | null;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export interface PinnedChat {
  id: ID;
  providerId: ID;
  profileId: ID;
  spaceId: ID | null;
  url: string;
  chatKey: string;
  title: string;
  favorite: boolean;
  sortKey: SortKey;
  createdAt: EpochMs;
  lastOpenedAt: EpochMs | null;
}

export interface Favorite {
  id: ID;
  kind: 'session' | 'pinned-chat' | 'prompt' | 'note';
  refId: ID;
  profileId: ID | null;
  spaceId: ID | null;
  sortKey: SortKey;
  createdAt: EpochMs;
}

/* ── Notes, prompts, clips ───────────────────────────────────────────── */

export type NoteScope = 'global' | 'space' | 'provider' | 'chat';

export interface Note {
  id: ID;
  title: string;
  bodyMd: string;
  scope: NoteScope;
  spaceId: ID | null;
  providerId: ID | null;
  chatKey: string | null;
  tags: string[];
  archived: boolean;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

/** Body syntax: {{name}} or {{name|default}}. */
export interface PromptVariable {
  name: string;
  label: string | null;
  defaultValue: string;
  multiline: boolean;
}

export interface PromptTemplate {
  id: ID;
  title: string;
  body: string;
  variables: PromptVariable[];
  tags: string[];
  favorite: boolean;
  usageCount: number;
  lastUsedAt: EpochMs | null;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export type PromptAction = 'staged' | 'copied' | 'dispatched' | 'deep-linked';

export interface DispatchTargetRecord {
  tabId: ID;
  providerId: ID;
  profileId: ID;
  url: string;
  result: 'pasted' | 'inserted' | 'failed' | 'skipped';
}

export interface PromptHistoryEntry {
  id: ID;
  body: string;
  templateId: ID | null;
  variables: Record<string, string> | null;
  action: PromptAction;
  targets: DispatchTargetRecord[];
  createdAt: EpochMs;
}

export interface Draft {
  /** spaceId, or 'global'. */
  id: ID;
  body: string;
  templateId: ID | null;
  variables: Record<string, string>;
  updatedAt: EpochMs;
}

export type CaptureMethod = 'context-menu' | 'shortcut' | 'clipboard' | 'manual' | 'extension';

export interface Clip {
  id: ID;
  bodyText: string;
  bodyMd: string | null;
  sourceProviderId: ID | null;
  sourceProfileId: ID | null;
  sourceUrl: string | null;
  sourceTitle: string | null;
  chatKey: string | null;
  captureMethod: CaptureMethod;
  tags: string[];
  note: string | null;
  favorite: boolean;
  createdAt: EpochMs;
  updatedAt: EpochMs;
}

export type SitePermissionName = 'media' | 'notifications' | 'clipboard-read';

export interface SitePermission {
  id: ID;
  profileId: ID;
  origin: string;
  permission: SitePermissionName;
  decision: 'allow' | 'deny';
  updatedAt: EpochMs;
}

/* ── Settings ─────────────────────────────────────────────────────────── */

export interface AppSettings {
  hibernation: {
    /** Minutes in the background before hibernating; null = never. */
    idleMinutes: number | null;
    maxLiveViews: number;
    memoryBudgetMB: number;
    snapshots: boolean;
  };
  dispatch: { restoreClipboard: boolean };
  history: { retentionDays: number; maxEntries: number };
  /** 'chromium' strips the Electron/app tokens from the user agent. Takes effect after restart. */
  userAgent: 'chromium' | 'electron-default';
  theme: 'dark';
  shortcuts: ShortcutConfig;
  backup: {
    /** Folder for database backups; chosen in a system dialog, never typed by the UI. */
    dir: string | null;
    /** Back up once a day when the app runs. */
    auto: boolean;
    /** Newest backup per day is kept for this many days. */
    keepDaily: number;
    lastBackupAt: EpochMs | null;
  };
}

export const DEFAULT_SETTINGS: AppSettings = {
  hibernation: { idleMinutes: 15, maxLiveViews: 4, memoryBudgetMB: 2500, snapshots: true },
  dispatch: { restoreClipboard: true },
  history: { retentionDays: 180, maxEntries: 5000 },
  userAgent: 'chromium',
  theme: 'dark',
  shortcuts: DEFAULT_SHORTCUT_CONFIG,
  backup: { dir: null, auto: true, keepDaily: 7, lastBackupAt: null },
};

/* ── Inputs ───────────────────────────────────────────────────────────── */

export interface ProviderInput {
  id?: ID;
  name: string;
  homeUrl: string;
  color: string;
  iconDataUrl?: string | null;
  enabled?: boolean;
  capabilityOverride?: Partial<ProviderCapabilities> | null;
}

export interface NoteInput {
  id?: ID;
  title: string;
  bodyMd: string;
  scope: NoteScope;
  spaceId?: ID | null;
  providerId?: ID | null;
  chatKey?: string | null;
  tags?: string[];
}

export interface TemplateInput {
  id?: ID;
  title: string;
  body: string;
  tags?: string[];
  favorite?: boolean;
}

export interface ClipInput {
  bodyText: string;
  bodyMd?: string | null;
  sourceProviderId?: ID | null;
  sourceProfileId?: ID | null;
  sourceUrl?: string | null;
  sourceTitle?: string | null;
  captureMethod: CaptureMethod;
  tags?: string[];
  note?: string | null;
}

export type ClipPatch = Partial<Pick<Clip, 'tags' | 'note' | 'favorite' | 'bodyMd'>>;

export type FavoriteKind = Favorite['kind'];

/* ── Search ───────────────────────────────────────────────────────────── */

export type SearchKind = 'note' | 'prompt' | 'history' | 'clip' | 'chat' | 'tab';

export interface SearchHit {
  kind: SearchKind;
  refId: ID;
  title: string;
  /** Matched text with SEARCH_MARK_OPEN / SEARCH_MARK_CLOSE around the hits. */
  snippet: string;
  /** Full text, only for prompt history (so it can go back into the composer). */
  body: string | null;
}

export const SEARCH_MARK_OPEN = '\u0002';
export const SEARCH_MARK_CLOSE = '\u0003';

/* ── Export, import, backup ───────────────────────────────────────────── */

export const EXPORT_FORMAT = 'ai-command-center-export';

/** JSON export. Never contains cookies, partitions or snapshots: those belong to the providers. */
export interface ExportFileV1 {
  format: typeof EXPORT_FORMAT;
  version: 1;
  exportedAt: EpochMs;
  data: {
    profiles: Profile[];
    providers: Provider[];
    spaces: Space[];
    folders: Folder[];
    tabs: Tab[];
    pinnedChats: PinnedChat[];
    favorites: Favorite[];
    notes: Note[];
    promptTemplates: PromptTemplate[];
    promptHistory: PromptHistoryEntry[];
    drafts: Draft[];
    clips: Clip[];
    settings: AppSettings;
  };
}

export interface ImportResult {
  added: number;
  updated: number;
  skipped: number;
}

export interface BackupInfo {
  /** Opaque handle main keeps for the chosen file, so the UI never passes a path to restore. */
  token: string;
  fileName: string;
  modifiedAt: EpochMs;
  bytes: number;
  counts: { tabs: number; notes: number; clips: number; templates: number };
}

export interface DataInfo {
  userData: string;
  dbBytes: number;
  snapshotsBytes: number;
}

import type {
  AppSettings,
  BackupInfo,
  BrowserInfo,
  Clip,
  ClipInput,
  ClipPatch,
  DataInfo,
  Draft,
  Favorite,
  FavoriteKind,
  Folder,
  ID,
  ImportResult,
  Note,
  NoteInput,
  PinnedChat,
  PreflightResult,
  Profile,
  PromptHistoryEntry,
  PromptTemplate,
  Provider,
  ProviderInput,
  SearchHit,
  Space,
  Tab,
  TemplateInput,
} from './domain';
import type { Platform, ShortcutConfig } from './shortcuts';
import type { HistoryAction, InsertMode, InsertResult, Rect, SlotId, ViewEvent, ViewSpec, ZoomAction } from './view-host';

export type DeepPartial<T> = { [K in keyof T]?: T[K] extends object ? DeepPartial<T[K]> : T[K] };

export interface BootstrapData {
  platform: Platform;
  profiles: Profile[];
  providers: Provider[];
  spaces: Space[];
  folders: Folder[];
  tabs: Tab[];
  pinnedChats: PinnedChat[];
  favorites: Favorite[];
  templates: PromptTemplate[];
  history: PromptHistoryEntry[];
  notes: Note[];
  clips: Clip[];
  settings: AppSettings;
  closedTabCount: number;
}

/** Selected text read from a page, for a clip. */
export interface PageSelection {
  text: string;
  html: string | null;
  url: string;
  title: string;
}

export type HistoryAddInput = Omit<PromptHistoryEntry, 'id' | 'createdAt'>;

/** renderer → main request/response channels. `req: void` means no argument. */
export interface IpcInvoke {
  'app.bootstrap': { req: void; res: BootstrapData };
  'ui.get': { req: { key: string }; res: string | null };
  'ui.set': { req: { key: string; value: string }; res: void };
  'settings.update': { req: DeepPartial<AppSettings>; res: AppSettings };
  /** Replaces the whole shortcut config (a merge can't express "back to default"). */
  'settings.setShortcuts': { req: ShortcutConfig; res: AppSettings };

  'view.ensure': { req: ViewSpec; res: void };
  'view.show': { req: { tabId: ID; slot: SlotId; bounds: Rect }; res: void };
  'view.lifecycle': { req: { tabId: ID; state: 'background' | 'hibernated' }; res: void };
  'view.navigate': { req: { tabId: ID; url: string }; res: void };
  'view.insertText': { req: { tabId: ID; text: string; mode?: InsertMode }; res: InsertResult };
  'view.captureSlots': { req: void; res: Partial<Record<SlotId, string | null>> };
  'view.popout': { req: { tabId: ID }; res: void };
  'view.resolveAuth': { req: { tabId: ID }; res: void };
  /** Saves the page's current selection as a clip request (emits 'clip-request'). False when nothing is selected. */
  'view.clipSelection': { req: { tabId: ID }; res: boolean };
  'shell.openExternal': { req: { url: string }; res: void };
  'clipboard.writeText': { req: { text: string }; res: void };
  /** The Chrome/Edge/Brave install "browser" mode uses, or null if none was found. */
  'browser.detect': { req: void; res: BrowserInfo | null };
  /** Opens the tab's site in a real browser app window with that profile's own browser data. */
  'browser.open': { req: { tabId: ID }; res: BrowserInfo };
  'preflight.run': { req: { url: string }; res: PreflightResult };

  'providers.save': { req: ProviderInput; res: Provider };
  'providers.delete': { req: { id: ID; closeTabs: boolean }; res: void };
  'providers.recheck': { req: { id: ID }; res: Provider };
  'profiles.create': { req: { name: string; color: string }; res: Profile };
  'profiles.delete': { req: { id: ID }; res: void };

  'spaces.create': { req: { name: string; icon: string; color: string; defaultProfileId: ID | null }; res: Space };
  'spaces.update': {
    req: { id: ID; patch: Partial<Pick<Space, 'name' | 'icon' | 'color' | 'defaultProfileId'>> };
    res: Space;
  };
  'spaces.delete': { req: { id: ID }; res: void };

  'tabs.open': {
    req: { providerId: ID; profileId: ID; spaceId: ID; url?: string; isolated?: boolean };
    res: Tab;
  };
  'tabs.update': { req: { id: ID; patch: Partial<Pick<Tab, 'keepAlive'>> }; res: Tab };
  /** Moves a tab into a space and folder (null = loose), before `beforeId` or at the end. */
  'tabs.move': { req: { id: ID; spaceId: ID; folderId: ID | null; beforeId: ID | null }; res: Tab };
  'tabs.close': { req: { id: ID }; res: void };
  'tabs.reopen': { req: void; res: Tab | null };

  'folders.create': { req: { spaceId: ID; name: string }; res: Folder };
  'folders.update': { req: { id: ID; patch: Partial<Pick<Folder, 'name' | 'collapsed'>> }; res: Folder };
  /** Its tabs stay in the space, outside any folder; returns them with their new order. */
  'folders.delete': { req: { id: ID }; res: Tab[] };
  'folders.move': { req: { id: ID; beforeId: ID | null }; res: Folder };

  'pinned.create': { req: { tabId: ID; spaceId: ID | null }; res: PinnedChat };
  'pinned.delete': { req: { id: ID }; res: void };
  'pinned.touch': { req: { id: ID }; res: void };

  /** For 'session' the refId is the provider id and profileId is required. */
  'favorites.add': { req: { kind: FavoriteKind; refId: ID; profileId: ID | null }; res: Favorite };
  'favorites.remove': { req: { id: ID }; res: void };
  'favorites.move': { req: { id: ID; beforeId: ID | null }; res: Favorite };

  'clips.save': { req: ClipInput; res: Clip };
  'clips.update': { req: { id: ID; patch: ClipPatch }; res: Clip };
  'clips.delete': { req: { id: ID }; res: void };

  'search.query': { req: { q: string; limit?: number }; res: SearchHit[] };

  /** Opens a save dialog (json) or folder picker (markdown). Null when cancelled. */
  'data.export': { req: { format: 'json' | 'markdown' }; res: { path: string; files: number } | null };
  /** Opens a file picker, then merges by id (the newer copy wins). Null when cancelled. */
  'data.import': { req: void; res: ImportResult | null };
  /** Backs up the database into the backup folder (asks for one the first time). Null when cancelled. */
  'data.backup': { req: void; res: { path: string } | null };
  'data.chooseBackupDir': { req: void; res: AppSettings | null };
  /** Opens a file picker and checks the file is a backup of this app. Null when cancelled. */
  'data.inspectBackup': { req: void; res: BackupInfo | null };
  /** Replaces the database with the inspected backup (a safety copy is kept), then restarts. */
  'data.restore': { req: { token: string }; res: void };
  'data.info': { req: void; res: DataInfo };
  'data.clearSnapshots': { req: void; res: { removed: number } };

  'notes.save': { req: NoteInput; res: Note };
  'notes.delete': { req: { id: ID }; res: void };
  'templates.save': { req: TemplateInput; res: PromptTemplate };
  'templates.delete': { req: { id: ID }; res: void };
  'templates.used': { req: { id: ID }; res: void };
  'history.add': { req: HistoryAddInput; res: PromptHistoryEntry };
  'history.list': { req: { limit: number }; res: PromptHistoryEntry[] };
  'drafts.get': { req: { id: ID }; res: Draft | null };
  'drafts.save': { req: Draft; res: void };
}

/** renderer → main fire-and-forget channels. */
export interface IpcSend {
  'view.bounds': { slot: SlotId; bounds: Rect };
  'view.clearSlot': { slot: SlotId };
  'view.history': { tabId: ID; action: HistoryAction };
  'view.focus': { tabId: ID };
  'view.zoom': { tabId: ID; action: ZoomAction };
  'view.setVisible': { visible: boolean };
}

/** main → renderer events. */
export interface IpcEvents {
  'view.event': ViewEvent;
}

export type InvokeChannel = keyof IpcInvoke;
export type SendChannel = keyof IpcSend;
export type EventChannel = keyof IpcEvents;
export type InvokeReq<K extends InvokeChannel> = IpcInvoke[K]['req'];
export type InvokeRes<K extends InvokeChannel> = IpcInvoke[K]['res'];
export type InvokeArgs<K extends InvokeChannel> = InvokeReq<K> extends void ? [] : [req: InvokeReq<K>];

/** Every channel in a runtime list, so the preload can allowlist them. Typed to stay in sync. */
const INVOKE_RECORD: Record<InvokeChannel, true> = {
  'app.bootstrap': true,
  'ui.get': true,
  'ui.set': true,
  'settings.update': true,
  'settings.setShortcuts': true,
  'view.ensure': true,
  'view.show': true,
  'view.lifecycle': true,
  'view.navigate': true,
  'view.insertText': true,
  'view.captureSlots': true,
  'view.popout': true,
  'view.resolveAuth': true,
  'view.clipSelection': true,
  'shell.openExternal': true,
  'clipboard.writeText': true,
  'browser.detect': true,
  'browser.open': true,
  'preflight.run': true,
  'providers.save': true,
  'providers.delete': true,
  'providers.recheck': true,
  'profiles.create': true,
  'profiles.delete': true,
  'spaces.create': true,
  'spaces.update': true,
  'spaces.delete': true,
  'tabs.open': true,
  'tabs.update': true,
  'tabs.move': true,
  'tabs.close': true,
  'tabs.reopen': true,
  'folders.create': true,
  'folders.update': true,
  'folders.delete': true,
  'folders.move': true,
  'pinned.create': true,
  'pinned.delete': true,
  'pinned.touch': true,
  'favorites.add': true,
  'favorites.remove': true,
  'favorites.move': true,
  'clips.save': true,
  'clips.update': true,
  'clips.delete': true,
  'search.query': true,
  'data.export': true,
  'data.import': true,
  'data.backup': true,
  'data.chooseBackupDir': true,
  'data.inspectBackup': true,
  'data.restore': true,
  'data.info': true,
  'data.clearSnapshots': true,
  'notes.save': true,
  'notes.delete': true,
  'templates.save': true,
  'templates.delete': true,
  'templates.used': true,
  'history.add': true,
  'history.list': true,
  'drafts.get': true,
  'drafts.save': true,
};
const SEND_RECORD: Record<SendChannel, true> = {
  'view.bounds': true,
  'view.clearSlot': true,
  'view.history': true,
  'view.focus': true,
  'view.zoom': true,
  'view.setVisible': true,
};
const EVENT_RECORD: Record<EventChannel, true> = { 'view.event': true };

export const INVOKE_CHANNELS = Object.keys(INVOKE_RECORD) as InvokeChannel[];
export const SEND_CHANNELS = Object.keys(SEND_RECORD) as SendChannel[];
export const EVENT_CHANNELS = Object.keys(EVENT_RECORD) as EventChannel[];

/** Errors cross IPC as data so the renderer gets a clean message and code. */
export type IpcResult<T> = { ok: true; data: T } | { ok: false; error: { code: string; message: string } };

/** What the preload exposes as `window.acc`. */
export interface AccBridge {
  readonly platform: Platform;
  invoke<K extends InvokeChannel>(channel: K, ...args: InvokeArgs<K>): Promise<InvokeRes<K>>;
  send<K extends SendChannel>(channel: K, payload: IpcSend[K]): void;
  on<K extends EventChannel>(channel: K, listener: (payload: IpcEvents[K]) => void): () => void;
}

export class AccError extends Error {
  constructor(
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = 'AccError';
  }
}

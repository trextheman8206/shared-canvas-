import type { ID, PreflightResult } from './domain';
import type { ShortcutId } from './shortcuts';

// The runtime boundary. The shell only talks to provider views through this interface,
// so Electron today and Tauri / a web iframe host later can sit behind it.

export type SlotId = 'pane-0' | 'pane-1';
export const SLOT_IDS: readonly SlotId[] = ['pane-0', 'pane-1'];

/** CSS px of the shell == DIP while the shell zoom is 1. */
export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ViewSpec {
  tabId: ID;
  /** Optional URL override. Main re-reads tab → profile → partition from the DB; the UI never picks a partition. */
  url?: string;
}

export type ViewLifecycle = 'active' | 'background' | 'hibernated';
export type InsertMode = 'paste' | 'insertText';
export type HistoryAction = 'back' | 'forward' | 'reload' | 'hard-reload' | 'stop';
export type ZoomAction = 'in' | 'out' | 'reset';

export interface InsertResult {
  ok: boolean;
  mode: InsertMode | null;
  reason?: 'no-view' | 'disabled' | 'not-visible' | 'timeout' | 'error';
}

export interface HostCapabilities {
  runtime: 'electron' | 'tauri' | 'web';
  /** 'native-overlay': views are native layers placed over slot rects. 'dom': the slot renders the view itself. */
  renderMode: 'native-overlay' | 'dom';
  /** Views are top-level browsing contexts, so X-Frame-Options / frame-ancestors don't apply. */
  nativeTopLevel: boolean;
  sessionPartitions: boolean;
  snapshots: boolean;
  textInsertion: boolean;
  memoryMetrics: boolean;
  preflight: 'main-process' | 'server-route' | 'none';
}

export type ViewEvent =
  | { type: 'navigated'; tabId: ID; url: string; inPage: boolean; httpStatus: number | null }
  | { type: 'title'; tabId: ID; title: string }
  | { type: 'favicon'; tabId: ID; url: string }
  | { type: 'loading'; tabId: ID; loading: boolean }
  | { type: 'history'; tabId: ID; canGoBack: boolean; canGoForward: boolean }
  | { type: 'load-failed'; tabId: ID; code: number; description: string; url: string; retryInMs: number | null }
  | { type: 'load-recovered'; tabId: ID }
  | { type: 'crashed'; tabId: ID; reason: string }
  | { type: 'responsiveness'; tabId: ID; responsive: boolean }
  /** url null = cleared. */
  | { type: 'auth-blocked'; tabId: ID; url: string | null }
  | { type: 'lifecycle'; tabId: ID; state: ViewLifecycle; snapshotUrl: string | null }
  | { type: 'focus'; tabId: ID }
  | { type: 'shortcut'; tabId: ID | null; actionId: ShortcutId }
  /** A provider page asked to open a link in a new tab; the shell decides where. */
  | { type: 'open-request'; tabId: ID; url: string; providerId: ID | null; profileId: ID }
  /**
   * The user asked to save text they selected on a page (context menu or shortcut). `html` is
   * what the page put on the clipboard for that selection, when it offered any.
   */
  | {
      type: 'clip-request';
      tabId: ID;
      text: string;
      html: string | null;
      url: string;
      title: string;
      method: 'context-menu' | 'shortcut';
      withNote: boolean;
    }
  | { type: 'memory'; liveViews: number; usedMB: number; samples: Array<{ tabId: ID; workingSetMB: number }> }
  | { type: 'zoom'; tabId: ID; factor: number };

export interface IViewHostAdapter {
  readonly capabilities: HostCapabilities;

  /** Create the view if missing, or wake it if hibernated. Idempotent. */
  ensureView(spec: ViewSpec): Promise<void>;
  /** Attach a tab to a slot; whatever was there moves to the background. */
  showInSlot(tabId: ID, slot: SlotId, bounds: Rect): Promise<void>;
  /** High frequency, fire-and-forget. Callers coalesce to one call per frame. */
  setSlotBounds(slot: SlotId, bounds: Rect): void;
  clearSlot(slot: SlotId): void;
  setLifecycle(tabId: ID, state: Exclude<ViewLifecycle, 'active'>): Promise<void>;

  navigate(tabId: ID, url: string): Promise<void>;
  history(tabId: ID, action: HistoryAction): void;
  zoom(tabId: ID, action: ZoomAction): void;
  focus(tabId: ID): void;
  insertText(tabId: ID, text: string, mode?: InsertMode): Promise<InsertResult>;

  /** Overlay support: capture what each slot shows, then hide/show the native layers. */
  captureSlots(): Promise<Partial<Record<SlotId, string | null>>>;
  setViewsVisible(visible: boolean): void;

  openManagedWindow(tabId: ID): Promise<void>;
  openExternal(url: string): Promise<void>;
  resolveAuthBlock(tabId: ID): Promise<void>;
  preflight(url: string): Promise<PreflightResult>;

  on(listener: (e: ViewEvent) => void): () => void;
}

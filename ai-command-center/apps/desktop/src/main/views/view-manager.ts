import {
  BrowserWindow,
  ClipboardItem,
  WebContentsView,
  clipboard,
  type ContextMenuParams,
  type WebContents,
} from 'electron';
import {
  ALWAYS_RESERVED,
  AccError,
  DEFAULT_SHORTCUT_CONFIG,
  SLOT_IDS,
  effectiveCapabilities,
  isLoopbackUrl,
  matchShortcut,
  normalizeHttpUrl,
  type HistoryAction,
  type ID,
  type InsertMode,
  type InsertResult,
  type Platform,
  type Rect,
  type ShortcutConfig,
  type SlotId,
  type ViewEvent,
  type ViewLifecycle,
  type ZoomAction,
} from '@acc/contracts';
import type { Repo } from '../db/repo';
import { BG_COLOR } from '../env';
import { showViewContextMenu } from './context-menu';
import { openExternal, type PopupPolicy } from './popups';
import { partitionFor, type SessionRegistry } from './sessions';
import { toOverlayDataUrl, type SnapshotStore } from './snapshots';

const ZOOM_STEPS = [0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
const READY_FALLBACK_MS = 4000;
const SNAPSHOT_TIMEOUT_MS = 500;

export interface ManagedView {
  tabId: ID;
  providerId: ID;
  profileId: ID;
  partition: string;
  view: WebContentsView | null;
  state: ViewLifecycle;
  slot: SlotId | null;
  attached: boolean;
  /** Painted enough to show without a white flash. Until then the shell shows a snapshot/skeleton. */
  ready: boolean;
  url: string;
  loading: boolean;
  backgroundSince: number;
  lastInputAt: number;
  pendingDispatch: number;
  crashed: string | null;
  loadError: { code: number; url: string } | null;
  authBlockedUrl: string | null;
  failBackoffMs: number;
  retryTimer: NodeJS.Timeout | null;
  readyTimer: NodeJS.Timeout | null;
  snapshotUrl: string | null;
}

export interface ViewManagerDeps {
  win: BrowserWindow;
  repo: Repo;
  emit: (e: ViewEvent) => void;
  snapshots: SnapshotStore;
  sessions: SessionRegistry;
  popups: PopupPolicy;
  platform: Platform;
  hidden: boolean;
  /** Called after anything that may change how many views are live (the Memory Guard listens). */
  onActivity: () => void;
}

async function withTimeout<T>(p: Promise<T>, ms: number): Promise<T | null> {
  let timer: NodeJS.Timeout | undefined;
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), ms);
  });
  try {
    return await Promise.race([p, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

/** Copies the clipboard's current contents into fresh items so they survive being overwritten. */
async function saveClipboard(): Promise<ClipboardItem[]> {
  try {
    const items = await clipboard.read();
    const out: ClipboardItem[] = [];
    for (const item of items) {
      const data: Record<string, Blob> = {};
      for (const type of item.types) {
        if (type === 'electron application/bookmark') continue;
        const blob = await item.getType(type).catch(() => null);
        if (blob instanceof Blob) data[type] = blob;
      }
      if (Object.keys(data).length) out.push(new ClipboardItem(data));
    }
    return out;
  } catch {
    return [];
  }
}

const roundRect = (r: Rect): Rect => ({
  x: Math.round(r.x),
  y: Math.round(r.y),
  width: Math.max(0, Math.round(r.width)),
  height: Math.max(0, Math.round(r.height)),
});

/**
 * Owns every provider WebContentsView: creation, slot attachment, bounds, lifecycle
 * (active / background / hibernated), crash and load-failure handling, and prompt insertion.
 */
export class ViewManager {
  private readonly views = new Map<ID, ManagedView>();
  private readonly slots: Record<SlotId, { tabId: ID | null; bounds: Rect; seq: number }> = {
    'pane-0': { tabId: null, bounds: { x: 0, y: 0, width: 0, height: 0 }, seq: 0 },
    'pane-1': { tabId: null, bounds: { x: 0, y: 0, width: 0, height: 0 }, seq: 0 },
  };
  private viewsVisible = true;
  private shortcuts: ShortcutConfig = DEFAULT_SHORTCUT_CONFIG;

  constructor(private readonly d: ViewManagerDeps) {}

  /** The user's shortcut bindings and the ones handed back to pages. Read on every key press. */
  setShortcutConfig(cfg: ShortcutConfig): void {
    this.shortcuts = cfg;
  }

  /** Snapshots were deleted from disk: stop pointing the shell at them. */
  forgetSnapshots(): void {
    for (const mv of this.views.values()) mv.snapshotUrl = null;
  }

  /* ── Queries ───────────────────────────────────────────────────────── */

  get(tabId: ID): ManagedView | undefined {
    return this.views.get(tabId);
  }

  liveViews(): ManagedView[] {
    return [...this.views.values()].filter((v) => v.view !== null);
  }

  slotState(): Record<SlotId, ID | null> {
    return { 'pane-0': this.slots['pane-0'].tabId, 'pane-1': this.slots['pane-1'].tabId };
  }

  areViewsVisible(): boolean {
    return this.viewsVisible;
  }

  /* ── Lifecycle ─────────────────────────────────────────────────────── */

  /** Create the view if missing, or wake it if hibernated/crashed. Idempotent. */
  async ensure(tabId: ID, urlOverride?: string): Promise<ManagedView> {
    const existing = this.views.get(tabId);
    if (existing?.view) {
      if (urlOverride) this.load(existing, urlOverride);
      return existing;
    }

    const tab = this.d.repo.getTab(tabId);
    if (tab.closedAt !== null) throw new AccError('TAB_CLOSED', 'That tab was closed.');
    const provider = this.d.repo.getProvider(tab.providerId);
    const mode = effectiveCapabilities(provider).embedMode;
    if (mode === 'external' || mode === 'browser') {
      throw new AccError('EXTERNAL_PROVIDER', `${provider.name} opens outside the app.`);
    }
    const profile = this.d.repo.getProfile(tab.profileId);
    const partition = partitionFor(profile, provider.id, tab.isolated);
    this.d.sessions.configure(partition, profile.id);

    const view = new WebContentsView({
      webPreferences: {
        partition,
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
        webviewTag: false,
        safeDialogs: true,
        spellcheck: true,
        backgroundThrottling: true,
      },
    });
    view.setBackgroundColor(BG_COLOR);

    const mv: ManagedView = existing ?? {
      tabId,
      providerId: provider.id,
      profileId: profile.id,
      partition,
      view: null,
      state: 'background',
      slot: null,
      attached: false,
      ready: false,
      url: tab.url,
      loading: false,
      backgroundSince: Date.now(),
      lastInputAt: 0,
      pendingDispatch: 0,
      crashed: null,
      loadError: null,
      authBlockedUrl: null,
      failBackoffMs: 0,
      retryTimer: null,
      readyTimer: null,
      snapshotUrl: tab.snapshotPath ? this.d.snapshots.urlFor(tabId, tab.updatedAt) : null,
    };
    Object.assign(mv, {
      view,
      partition,
      state: 'background' as const,
      attached: false,
      ready: false,
      loading: true,
      crashed: null,
      loadError: null,
      authBlockedUrl: null,
      failBackoffMs: 0,
      backgroundSince: Date.now(),
      url: urlOverride ?? (existing ? existing.url : tab.url),
    });
    this.views.set(tabId, mv);

    this.wire(mv, view.webContents);
    view.webContents.setZoomFactor(tab.zoomFactor);
    mv.readyTimer = setTimeout(() => this.markReady(mv), READY_FALLBACK_MS);
    this.load(mv, mv.url);

    this.d.emit({ type: 'lifecycle', tabId, state: 'background', snapshotUrl: mv.snapshotUrl });
    this.d.onActivity();
    return mv;
  }

  /** Attach a tab to a slot. Whatever was in the slot moves to the background. */
  async show(tabId: ID, slot: SlotId, bounds: Rect): Promise<void> {
    const s = this.slots[slot];
    s.bounds = roundRect(bounds);
    const seq = ++s.seq;

    for (const other of SLOT_IDS) {
      if (other !== slot && this.slots[other].tabId === tabId) {
        this.slots[other].tabId = null;
        this.slots[other].seq++;
      }
    }

    const mv = await this.ensure(tabId);
    if (seq !== s.seq) return; // a newer show/clear for this slot won

    const prevId = s.tabId;
    s.tabId = tabId;
    mv.slot = slot;
    mv.state = 'active';
    if (mv.ready) this.attach(mv);
    else this.applyBounds(mv);
    this.d.repo.touchTab(tabId);
    this.d.emit({ type: 'lifecycle', tabId, state: 'active', snapshotUrl: mv.snapshotUrl });

    if (prevId && prevId !== tabId) {
      const prev = this.views.get(prevId);
      if (prev && prev.slot === slot) await this.toBackground(prev);
    }
    this.d.onActivity();
  }

  setBounds(slot: SlotId, bounds: Rect): void {
    const s = this.slots[slot];
    s.bounds = roundRect(bounds);
    const mv = s.tabId ? this.views.get(s.tabId) : undefined;
    if (mv) this.applyBounds(mv);
  }

  clearSlot(slot: SlotId): void {
    const s = this.slots[slot];
    s.seq++;
    const id = s.tabId;
    s.tabId = null;
    const mv = id ? this.views.get(id) : undefined;
    if (mv && mv.slot === slot) void this.toBackground(mv);
  }

  async setLifecycle(tabId: ID, state: 'background' | 'hibernated'): Promise<void> {
    const mv = this.views.get(tabId);
    if (state === 'hibernated') {
      await this.hibernate(tabId);
      return;
    }
    if (mv?.slot) this.clearSlot(mv.slot);
  }

  /** Free the renderer: snapshot, close the webContents, keep URL/title/favicon/snapshot. */
  async hibernate(tabId: ID): Promise<void> {
    const mv = this.views.get(tabId);
    if (!mv) {
      const tab = this.d.repo.findTab(tabId);
      const snapshotUrl = tab?.snapshotPath ? this.d.snapshots.urlFor(tabId, tab.updatedAt) : null;
      this.d.emit({ type: 'lifecycle', tabId, state: 'hibernated', snapshotUrl });
      return;
    }
    if (mv.view && mv.attached) await this.captureSnapshot(mv);
    this.releaseSlot(mv);
    this.detach(mv);
    this.closeView(mv);
    mv.state = 'hibernated';
    this.d.emit({ type: 'lifecycle', tabId, state: 'hibernated', snapshotUrl: mv.snapshotUrl });
    this.d.onActivity();
  }

  /** Tab closed or deleted: drop the view entirely. */
  destroy(tabId: ID): void {
    const mv = this.views.get(tabId);
    if (!mv) return;
    this.releaseSlot(mv);
    this.detach(mv);
    this.closeView(mv);
    this.views.delete(tabId);
    this.d.onActivity();
  }

  /* ── Navigation & input ────────────────────────────────────────────── */

  async navigate(tabId: ID, rawUrl: string): Promise<void> {
    const url = normalizeHttpUrl(rawUrl);
    if (!url) throw new AccError('INVALID', 'Enter an http(s) address.');
    const mv = this.views.get(tabId);
    if (mv?.view) {
      this.clearErrors(mv);
      this.load(mv, url);
    } else {
      const woke = await this.ensure(tabId, url);
      this.clearErrors(woke);
    }
  }

  history(tabId: ID, action: HistoryAction): void {
    const mv = this.views.get(tabId);
    const wc = mv?.view?.webContents;
    if (!mv || !wc) {
      if (action === 'reload' || action === 'hard-reload') void this.ensure(tabId).catch(() => undefined);
      return;
    }
    switch (action) {
      case 'back':
        if (wc.navigationHistory.canGoBack()) wc.navigationHistory.goBack();
        break;
      case 'forward':
        if (wc.navigationHistory.canGoForward()) wc.navigationHistory.goForward();
        break;
      case 'reload':
        this.clearErrors(mv);
        if (mv.loadError || wc.getURL() === '') this.load(mv, mv.url);
        else wc.reload();
        break;
      case 'hard-reload':
        this.clearErrors(mv);
        wc.reloadIgnoringCache();
        break;
      case 'stop':
        wc.stop();
        break;
    }
  }

  zoom(tabId: ID, action: ZoomAction): void {
    const wc = this.views.get(tabId)?.view?.webContents;
    if (!wc) return;
    const cur = wc.getZoomFactor();
    let next = 1;
    if (action === 'in') next = ZOOM_STEPS.find((z) => z > cur + 0.001) ?? cur;
    else if (action === 'out') next = [...ZOOM_STEPS].reverse().find((z) => z < cur - 0.001) ?? cur;
    wc.setZoomFactor(next);
    this.d.repo.updateTab(tabId, { zoomFactor: next });
    this.d.emit({ type: 'zoom', tabId, factor: next });
  }

  focus(tabId: ID): void {
    this.views.get(tabId)?.view?.webContents.focus();
  }

  resolveAuth(tabId: ID): void {
    const mv = this.views.get(tabId);
    if (!mv) return;
    mv.authBlockedUrl = null;
    this.d.emit({ type: 'auth-blocked', tabId, url: null });
    const provider = this.d.repo.getProvider(mv.providerId);
    if (mv.view) this.load(mv, provider.homeUrl);
  }

  /**
   * Put the user's own prompt into the focused field of a visible pane: focus + paste
   * (clipboard saved and restored) or insertText. Never presses Enter.
   */
  async insertText(tabId: ID, text: string, mode?: InsertMode): Promise<InsertResult> {
    const mv = this.views.get(tabId);
    if (!mv?.view) return { ok: false, mode: null, reason: 'no-view' };
    if (!mv.slot) return { ok: false, mode: null, reason: 'not-visible' };
    const caps = effectiveCapabilities(this.d.repo.getProvider(mv.providerId));
    if (caps.dispatchMode === 'disabled') return { ok: false, mode: null, reason: 'disabled' };
    const use: InsertMode = mode ?? (caps.dispatchMode === 'insertText' ? 'insertText' : 'paste');

    mv.pendingDispatch++;
    try {
      const deadline = Date.now() + 15_000;
      while (mv.loading && Date.now() < deadline) await new Promise((r) => setTimeout(r, 100));
      if (mv.loading) return { ok: false, mode: null, reason: 'timeout' };
      const wc = mv.view?.webContents;
      if (!wc) return { ok: false, mode: null, reason: 'no-view' };
      wc.focus();
      if (use === 'insertText') {
        await wc.insertText(text);
      } else {
        const restore = this.d.repo.getAppSettings().dispatch.restoreClipboard ? await saveClipboard() : null;
        await clipboard.writeText(text);
        wc.paste();
        if (restore) {
          setTimeout(() => {
            void (async () => {
              if ((await clipboard.readText().catch(() => '')) !== text) return; // the user copied something since
              if (restore.length) await clipboard.write(restore);
              else await clipboard.clear();
            })().catch(() => undefined);
          }, 600);
        }
      }
      mv.lastInputAt = Date.now();
      return { ok: true, mode: use };
    } catch {
      return { ok: false, mode: null, reason: 'error' };
    } finally {
      mv.pendingDispatch--;
    }
  }

  /* ── Clips ─────────────────────────────────────────────────────────── */

  /**
   * The user asked to save what they selected on the page. Reads the selection the way Ctrl+C
   * would (so the page's own copy formatting comes along as HTML), then asks the shell to save
   * it. Returns false when nothing is selected.
   */
  async clipSelection(tabId: ID, method: 'context-menu' | 'shortcut', withNote = false, fallbackText = ''): Promise<boolean> {
    const mv = this.views.get(tabId);
    const wc = mv?.view?.webContents;
    if (!mv || !wc) return false;
    const sel = await this.readSelection(wc);
    const text = sel?.text.trim() ? sel.text : fallbackText;
    if (!text.trim()) return false;
    this.d.emit({
      type: 'clip-request',
      tabId,
      text,
      html: sel?.text.trim() ? sel.html : null,
      url: wc.getURL(),
      title: wc.getTitle(),
      method,
      withNote,
    });
    return true;
  }

  /** Copies the page's selection, reads text and HTML, then puts the user's clipboard back. */
  private async readSelection(wc: WebContents): Promise<{ text: string; html: string | null } | null> {
    const saved = await saveClipboard();
    try {
      await clipboard.clear();
      wc.copy();
      const deadline = Date.now() + 500;
      let text = '';
      while (Date.now() < deadline) {
        text = await clipboard.readText().catch(() => '');
        if (text) break;
        await new Promise((r) => setTimeout(r, 25));
      }
      if (!text) return null;
      let html: string | null = null;
      for (const item of await clipboard.read().catch(() => [] as ClipboardItem[])) {
        if (!item.types.includes('text/html')) continue;
        html = await (await item.getType('text/html')).text();
        break;
      }
      return { text, html };
    } finally {
      if (saved.length) await clipboard.write(saved).catch(() => undefined);
      else clipboard.clear();
    }
  }

  /* ── Overlay support ───────────────────────────────────────────────── */

  async captureSlots(): Promise<Partial<Record<SlotId, string | null>>> {
    const out: Partial<Record<SlotId, string | null>> = {};
    for (const slot of SLOT_IDS) {
      const id = this.slots[slot].tabId;
      const mv = id ? this.views.get(id) : undefined;
      if (!mv?.view || !mv.attached) {
        out[slot] = null;
        continue;
      }
      const img = await withTimeout(mv.view.webContents.capturePage(), SNAPSHOT_TIMEOUT_MS).catch(() => null);
      out[slot] = img ? toOverlayDataUrl(img) : null;
    }
    return out;
  }

  setViewsVisible(visible: boolean): void {
    this.viewsVisible = visible;
    for (const mv of this.views.values()) if (mv.view && mv.attached) mv.view.setVisible(visible);
  }

  /* ── Pop-out ───────────────────────────────────────────────────────── */

  async popout(tabId: ID): Promise<void> {
    const tab = this.d.repo.getTab(tabId);
    const profile = this.d.repo.getProfile(tab.profileId);
    const partition = partitionFor(profile, tab.providerId, tab.isolated);
    this.d.sessions.configure(partition, profile.id);
    const w = new BrowserWindow({
      width: 1100,
      height: 820,
      show: !this.d.hidden,
      title: tab.title,
      backgroundColor: BG_COLOR,
      autoHideMenuBar: true,
      webPreferences: { partition, sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false },
    });
    w.setMenu(null);
    const ctx = { tabId, providerId: tab.providerId, profileId: profile.id, partition };
    w.webContents.setWindowOpenHandler((details) => this.d.popups.handle(ctx, details));
    w.webContents.on('did-create-window', (child) => this.d.popups.wireChild(child));
    await w.loadURL(this.views.get(tabId)?.url ?? tab.url).catch(() => undefined);
  }

  /* ── Internals ─────────────────────────────────────────────────────── */

  private load(mv: ManagedView, url: string): void {
    mv.url = url;
    void mv.view?.webContents.loadURL(url).catch(() => undefined); // failures surface via did-fail-load
  }

  private clearErrors(mv: ManagedView): void {
    if (mv.retryTimer) clearTimeout(mv.retryTimer);
    mv.retryTimer = null;
    mv.failBackoffMs = 0;
    if (mv.loadError) {
      mv.loadError = null;
      this.d.emit({ type: 'load-recovered', tabId: mv.tabId });
    }
    if (mv.authBlockedUrl) {
      mv.authBlockedUrl = null;
      this.d.emit({ type: 'auth-blocked', tabId: mv.tabId, url: null });
    }
  }

  private markReady(mv: ManagedView): void {
    if (mv.readyTimer) clearTimeout(mv.readyTimer);
    mv.readyTimer = null;
    if (mv.ready || !mv.view) return;
    mv.ready = true;
    if (mv.slot && this.slots[mv.slot].tabId === mv.tabId) this.attach(mv);
  }

  private attach(mv: ManagedView): void {
    if (!mv.view) return;
    if (!mv.attached) {
      this.d.win.contentView.addChildView(mv.view);
      mv.attached = true;
    }
    this.applyBounds(mv);
    mv.view.setVisible(this.viewsVisible);
  }

  private detach(mv: ManagedView): void {
    if (mv.view && mv.attached) this.d.win.contentView.removeChildView(mv.view);
    mv.attached = false;
  }

  private applyBounds(mv: ManagedView): void {
    if (mv.view && mv.slot) mv.view.setBounds(this.slots[mv.slot].bounds);
  }

  private releaseSlot(mv: ManagedView): void {
    if (mv.slot && this.slots[mv.slot].tabId === mv.tabId) {
      this.slots[mv.slot].tabId = null;
      this.slots[mv.slot].seq++;
    }
    mv.slot = null;
  }

  private async toBackground(mv: ManagedView): Promise<void> {
    if (mv.attached) await this.captureSnapshot(mv);
    // The tab may have been shown again while the snapshot was being taken.
    if (mv.slot && this.slots[mv.slot].tabId === mv.tabId) return;
    mv.slot = null;
    this.detach(mv);
    if (mv.view) {
      mv.state = 'background';
      mv.backgroundSince = Date.now();
      this.d.emit({ type: 'lifecycle', tabId: mv.tabId, state: 'background', snapshotUrl: mv.snapshotUrl });
    }
    this.d.onActivity();
  }

  private async captureSnapshot(mv: ManagedView): Promise<void> {
    if (!mv.view || !this.d.repo.getAppSettings().hibernation.snapshots) return;
    try {
      const img = await withTimeout(mv.view.webContents.capturePage(), SNAPSHOT_TIMEOUT_MS);
      if (!img) return;
      const file = await this.d.snapshots.save(mv.tabId, img);
      if (!file || !this.d.repo.findTab(mv.tabId)) return;
      this.d.repo.updateTab(mv.tabId, { snapshotPath: file });
      mv.snapshotUrl = this.d.snapshots.urlFor(mv.tabId);
    } catch {
      // Snapshots are best-effort.
    }
  }

  private closeView(mv: ManagedView): void {
    if (mv.retryTimer) clearTimeout(mv.retryTimer);
    if (mv.readyTimer) clearTimeout(mv.readyTimer);
    mv.retryTimer = null;
    mv.readyTimer = null;
    const wc = mv.view?.webContents;
    mv.view = null;
    mv.attached = false;
    mv.ready = false;
    mv.loading = false;
    if (wc && !wc.isDestroyed()) wc.close();
  }

  private emitHistory(mv: ManagedView, wc: WebContents): void {
    this.d.emit({
      type: 'history',
      tabId: mv.tabId,
      canGoBack: wc.navigationHistory.canGoBack(),
      canGoForward: wc.navigationHistory.canGoForward(),
    });
  }

  private onNavigate(mv: ManagedView, wc: WebContents, url: string, inPage: boolean, httpStatus: number | null): void {
    mv.url = url;
    if (this.d.repo.findTab(mv.tabId)) this.d.repo.updateTab(mv.tabId, { url });
    this.d.emit({ type: 'navigated', tabId: mv.tabId, url, inPage, httpStatus });
    this.emitHistory(mv, wc);

    const caps = effectiveCapabilities(this.d.repo.getProvider(mv.providerId));
    const blocked = caps.authBlockedPatterns.some((p) => {
      try {
        return new RegExp(p).test(url);
      } catch {
        return false;
      }
    });
    if (blocked && mv.authBlockedUrl !== url) {
      mv.authBlockedUrl = url;
      this.d.emit({ type: 'auth-blocked', tabId: mv.tabId, url });
    }
  }

  private onLoadFailed(mv: ManagedView, code: number, description: string, url: string): void {
    const retryInMs = isLoopbackUrl(url) ? (mv.failBackoffMs = Math.min(mv.failBackoffMs ? mv.failBackoffMs * 2 : 2000, 60_000)) : null;
    mv.loadError = { code, url };
    if (mv.retryTimer) clearTimeout(mv.retryTimer);
    mv.retryTimer = retryInMs
      ? setTimeout(() => {
          mv.retryTimer = null;
          if (mv.view) void mv.view.webContents.loadURL(url).catch(() => undefined);
        }, retryInMs)
      : null;
    this.markReady(mv);
    this.d.emit({ type: 'load-failed', tabId: mv.tabId, code, description, url, retryInMs });
  }

  private onCrashed(mv: ManagedView, reason: string): void {
    mv.crashed = reason;
    this.releaseSlot(mv);
    this.detach(mv);
    this.closeView(mv);
    this.d.emit({ type: 'crashed', tabId: mv.tabId, reason });
    this.d.onActivity();
  }

  private wire(mv: ManagedView, wc: WebContents): void {
    const live = () => mv.view?.webContents === wc;
    const tabId = mv.tabId;

    // Chromium fires did-finish-load for its own error page too, so a load only counts as a
    // recovery when no did-fail-load happened in the same loading cycle.
    let failedThisCycle = false;
    wc.on('did-start-loading', () => {
      if (!live()) return;
      failedThisCycle = false;
      mv.loading = true;
      this.d.emit({ type: 'loading', tabId, loading: true });
    });
    wc.on('did-stop-loading', () => {
      if (!live()) return;
      mv.loading = false;
      this.d.emit({ type: 'loading', tabId, loading: false });
      this.emitHistory(mv, wc);
      this.markReady(mv);
    });
    wc.on('dom-ready', () => {
      if (live()) setTimeout(() => live() && this.markReady(mv), 150);
    });
    wc.on('did-finish-load', () => {
      if (!live() || failedThisCycle) return;
      if (mv.loadError) {
        mv.loadError = null;
        mv.failBackoffMs = 0;
        this.d.emit({ type: 'load-recovered', tabId });
      }
    });
    wc.on('did-navigate', (_e, url, httpStatus) => {
      if (live()) this.onNavigate(mv, wc, url, false, httpStatus);
    });
    wc.on('did-navigate-in-page', (_e, url, isMainFrame) => {
      if (live() && isMainFrame) this.onNavigate(mv, wc, url, true, null);
    });
    wc.on('page-title-updated', (_e, title) => {
      if (!live() || !this.d.repo.findTab(tabId)) return;
      this.d.repo.updateTab(tabId, { title });
      this.d.emit({ type: 'title', tabId, title });
    });
    wc.on('page-favicon-updated', (_e, favicons) => {
      const icon = favicons[0];
      if (!live() || !icon || !this.d.repo.findTab(tabId)) return;
      this.d.repo.updateTab(tabId, { faviconUrl: icon });
      this.d.emit({ type: 'favicon', tabId, url: icon });
    });
    wc.on('did-fail-load', (_e, code, description, url, isMainFrame) => {
      if (!live() || !isMainFrame || code === -3) return; // -3 = ERR_ABORTED (navigation replaced)
      failedThisCycle = true;
      this.onLoadFailed(mv, code, description, url);
    });
    wc.on('render-process-gone', (_e, details) => {
      if (live()) this.onCrashed(mv, details.reason);
    });
    wc.on('unresponsive', () => live() && this.d.emit({ type: 'responsiveness', tabId, responsive: false }));
    wc.on('responsive', () => live() && this.d.emit({ type: 'responsiveness', tabId, responsive: true }));
    wc.on('focus', () => live() && this.d.emit({ type: 'focus', tabId }));
    wc.on('zoom-changed', (_e, dir) => live() && this.zoom(tabId, dir === 'in' ? 'in' : 'out'));

    // Reserved shortcuts are taken from the page and forwarded to the shell; other keys pass through.
    wc.on('before-input-event', (event, input) => {
      if (!live() || input.type !== 'keyDown') return;
      mv.lastInputAt = Date.now();
      const id = matchShortcut(
        { code: input.code, ctrl: input.control, shift: input.shift, alt: input.alt, meta: input.meta },
        this.d.platform,
        'global',
        this.shortcuts.overrides,
      );
      const handedToPage = id !== null && this.shortcuts.passthrough.includes(id) && !ALWAYS_RESERVED.includes(id);
      if (id && !handedToPage) {
        event.preventDefault();
        this.d.emit({ type: 'shortcut', tabId, actionId: id });
      }
    });
    wc.on('input-event', (_e, ev) => {
      if (live() && (ev.type === 'mouseDown' || ev.type === 'mouseWheel')) mv.lastInputAt = Date.now();
    });

    wc.on('context-menu', (_e, params: ContextMenuParams) => {
      if (!live()) return;
      showViewContextMenu(this.d.win, wc, params, this.d.repo.listProviders(), {
        openInNewTab: (url, providerId) =>
          this.d.emit({ type: 'open-request', tabId, url, providerId, profileId: mv.profileId }),
        openExternal,
        clip: (withNote) => void this.clipSelection(tabId, 'context-menu', withNote, params.selectionText),
      });
    });

    const ctx = { tabId, providerId: mv.providerId, profileId: mv.profileId, partition: mv.partition };
    wc.setWindowOpenHandler((details) => this.d.popups.handle(ctx, details));
    wc.on('did-create-window', (child) => this.d.popups.wireChild(child));
  }
}

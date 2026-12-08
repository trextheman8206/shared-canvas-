import { app, clipboard, ipcMain, type IpcMainEvent, type IpcMainInvokeEvent } from 'electron';
import { z } from 'zod';
import {
  AccError,
  normalizeHttpUrl,
  type AppSettings,
  type BootstrapData,
  type DeepPartial,
  type InvokeChannel,
  type InvokeReq,
  type InvokeRes,
  type IpcResult,
  type IpcSend,
  type Platform,
  type SendChannel,
} from '@acc/contracts';
import type { Repo } from './db/repo';
import { runPreflight } from './preflight';
import type { MemoryGuard } from './views/memory-guard';
import { openExternal, safeExternal } from './views/popups';
import type { SessionRegistry } from './views/sessions';
import type { SnapshotStore } from './views/snapshots';
import type { ViewManager } from './views/view-manager';

export interface IpcDeps {
  repo: Repo;
  views: ViewManager;
  guard: MemoryGuard;
  sessions: SessionRegistry;
  snapshots: SnapshotStore;
  /** Origins allowed to call IPC: app://shell/ and, in dev, the next dev server. */
  allowedPrefixes: string[];
}

/* ── Validation schemas ─────────────────────────────────────────────── */

const id = z.string().min(1).max(64);
const color = z.string().regex(/^#[0-9a-fA-F]{6}$/);
const httpUrl = z
  .string()
  .max(4096)
  .refine((s) => normalizeHttpUrl(s) !== null, 'Enter an http(s) address.');
const slot = z.enum(['pane-0', 'pane-1']);
const rect = z.object({ x: z.number(), y: z.number(), width: z.number().min(0), height: z.number().min(0) });
const strMap = z.record(z.string(), z.string());
const none = z.any();

const capabilityOverride = z
  .object({
    embedMode: z.enum(['native', 'iframe', 'external']),
    dispatchMode: z.enum(['paste', 'insertText', 'disabled']),
    authPopupHosts: z.array(z.string().max(253)).max(50),
    promptUrlTemplate: z.string().max(2048).nullable(),
  })
  .partial()
  .nullable();

const dispatchTarget = z.object({
  tabId: id,
  providerId: id,
  profileId: id,
  url: z.string().max(4096),
  result: z.enum(['pasted', 'inserted', 'failed', 'skipped']),
});

const settingsPatch = z
  .object({
    hibernation: z
      .object({
        idleMinutes: z.number().int().min(1).max(1440).nullable(),
        maxLiveViews: z.number().int().min(1).max(32),
        memoryBudgetMB: z.number().int().min(256).max(65536),
        snapshots: z.boolean(),
      })
      .partial(),
    dispatch: z.object({ restoreClipboard: z.boolean() }).partial(),
    history: z.object({ retentionDays: z.number().int().min(1), maxEntries: z.number().int().min(50) }).partial(),
    userAgent: z.enum(['chromium', 'electron-default']),
  })
  .partial();

/* ── Router ─────────────────────────────────────────────────────────── */

function toIpcError(err: unknown): { code: string; message: string } {
  if (err instanceof AccError) return { code: err.code, message: err.message };
  if (err instanceof z.ZodError) return { code: 'INVALID', message: err.issues[0]?.message ?? 'Invalid request.' };
  const message = err instanceof Error ? err.message : String(err);
  if (/FOREIGN KEY constraint failed/.test(message)) return { code: 'CONFLICT', message: 'That item is still in use.' };
  return { code: 'INTERNAL', message };
}

export function registerIpc(d: IpcDeps): void {
  const allowed = (url: string | undefined) => !!url && d.allowedPrefixes.some((p) => url.startsWith(p));

  function handle<K extends InvokeChannel>(
    channel: K,
    schema: z.ZodType,
    fn: (req: InvokeReq<K>, e: IpcMainInvokeEvent) => InvokeRes<K> | Promise<InvokeRes<K>>,
  ): void {
    ipcMain.handle(channel, async (event, raw): Promise<IpcResult<InvokeRes<K>>> => {
      if (!allowed(event.senderFrame?.url)) return { ok: false, error: { code: 'FORBIDDEN', message: 'Sender not allowed.' } };
      try {
        const req = schema.parse(raw) as InvokeReq<K>;
        return { ok: true, data: await fn(req, event) };
      } catch (err) {
        return { ok: false, error: toIpcError(err) };
      }
    });
  }

  function on<K extends SendChannel>(channel: K, schema: z.ZodType, fn: (payload: IpcSend[K], e: IpcMainEvent) => void): void {
    ipcMain.on(channel, (event, raw) => {
      if (!allowed(event.senderFrame?.url)) return;
      const parsed = schema.safeParse(raw);
      if (parsed.success) fn(parsed.data as IpcSend[K], event);
    });
  }

  const { repo, views } = d;

  /* App & settings */
  handle('app.bootstrap', none, (): BootstrapData => ({
    platform: process.platform as Platform,
    profiles: repo.listProfiles(),
    providers: repo.listProviders(),
    spaces: repo.listSpaces(),
    tabs: repo.listOpenTabs(),
    pinnedChats: repo.listPinned(),
    templates: repo.listTemplates(),
    history: repo.listHistory(50),
    notes: repo.listNotes(),
    settings: repo.getAppSettings(),
    closedTabCount: repo.closedTabCount(),
  }));
  handle('ui.get', z.object({ key: z.string().max(64) }), ({ key }) => repo.getSetting<string>(`ui:${key}`));
  handle('ui.set', z.object({ key: z.string().max(64), value: z.string().max(200_000) }), ({ key, value }) => {
    repo.setSetting(`ui:${key}`, value);
  });
  handle('settings.update', settingsPatch, (patch) => {
    const next: AppSettings = repo.updateAppSettings(patch as DeepPartial<AppSettings>);
    d.guard.schedule();
    return next;
  });

  /* Views */
  handle('view.ensure', z.object({ tabId: id, url: httpUrl.optional() }), async ({ tabId, url }) => {
    await views.ensure(tabId, url);
  });
  handle('view.show', z.object({ tabId: id, slot, bounds: rect }), ({ tabId, slot: s, bounds }) => views.show(tabId, s, bounds));
  handle('view.lifecycle', z.object({ tabId: id, state: z.enum(['background', 'hibernated']) }), ({ tabId, state }) =>
    views.setLifecycle(tabId, state),
  );
  handle('view.navigate', z.object({ tabId: id, url: httpUrl }), ({ tabId, url }) => views.navigate(tabId, url));
  handle(
    'view.insertText',
    z.object({ tabId: id, text: z.string().min(1).max(200_000), mode: z.enum(['paste', 'insertText']).optional() }),
    ({ tabId, text, mode }) => views.insertText(tabId, text, mode),
  );
  handle('view.captureSlots', none, () => views.captureSlots());
  handle('view.popout', z.object({ tabId: id }), ({ tabId }) => views.popout(tabId));
  handle('view.resolveAuth', z.object({ tabId: id }), ({ tabId }) => views.resolveAuth(tabId));
  handle('shell.openExternal', z.object({ url: z.string().max(4096) }), ({ url }) => {
    if (!safeExternal(url)) throw new AccError('INVALID', 'Only http(s) and mailto links can be opened.');
    openExternal(url);
  });
  handle('clipboard.writeText', z.object({ text: z.string().max(1_000_000) }), async ({ text }) => {
    await clipboard.writeText(text);
  });
  handle('preflight.run', z.object({ url: httpUrl }), ({ url }) => runPreflight(url, app.userAgentFallback));

  on('view.bounds', z.object({ slot, bounds: rect }), ({ slot: s, bounds }) => views.setBounds(s, bounds));
  on('view.clearSlot', z.object({ slot }), ({ slot: s }) => views.clearSlot(s));
  on(
    'view.history',
    z.object({ tabId: id, action: z.enum(['back', 'forward', 'reload', 'hard-reload', 'stop']) }),
    ({ tabId, action }) => views.history(tabId, action),
  );
  on('view.focus', z.object({ tabId: id }), ({ tabId }) => views.focus(tabId));
  on('view.zoom', z.object({ tabId: id, action: z.enum(['in', 'out', 'reset']) }), ({ tabId, action }) => views.zoom(tabId, action));
  on('view.setVisible', z.object({ visible: z.boolean() }), ({ visible }) => views.setViewsVisible(visible));

  /* Providers & profiles */
  handle(
    'providers.save',
    z.object({
      id: id.optional(),
      name: z.string().min(1).max(60),
      homeUrl: httpUrl,
      color,
      iconDataUrl: z.string().max(200_000).nullable().optional(),
      enabled: z.boolean().optional(),
      capabilityOverride: capabilityOverride.optional(),
    }),
    async (input) => {
      const saved = repo.saveProvider(input);
      if (saved.kind === 'custom' && (!input.id || saved.lastPreflight?.url !== saved.homeUrl)) {
        return repo.setPreflight(saved.id, await runPreflight(saved.homeUrl, app.userAgentFallback));
      }
      return saved;
    },
  );
  handle('providers.delete', z.object({ id, closeTabs: z.boolean() }), ({ id: providerId, closeTabs }) => {
    for (const tabId of repo.tabIdsWhere('providerId', providerId)) {
      if (closeTabs) views.destroy(tabId);
    }
    const removed = repo.deleteProvider(providerId, closeTabs);
    for (const tabId of removed) views.destroy(tabId);
  });
  handle('providers.recheck', z.object({ id }), async ({ id: providerId }) => {
    const p = repo.getProvider(providerId);
    return repo.setPreflight(p.id, await runPreflight(p.homeUrl, app.userAgentFallback));
  });
  handle('profiles.create', z.object({ name: z.string().min(1).max(40), color }), ({ name, color: c }) => repo.createProfile(name, c));
  handle('profiles.delete', z.object({ id }), async ({ id: profileId }) => {
    const tabIds = repo.tabIdsWhere('profileId', profileId);
    const profile = repo.getProfile(profileId);
    if (profile.isDefault) throw new AccError('PROFILE_DEFAULT', "The default profile can't be deleted.");
    for (const tabId of tabIds) views.destroy(tabId);
    repo.deleteProfile(profileId);
    await d.sessions.clearProfile(profile, repo.listProviders().map((p) => p.id));
  });

  /* Spaces */
  handle(
    'spaces.create',
    z.object({ name: z.string().min(1).max(40), icon: z.string().max(4), color, defaultProfileId: id.nullable() }),
    (input) => repo.createSpace(input),
  );
  handle(
    'spaces.update',
    z.object({
      id,
      patch: z.object({ name: z.string().min(1).max(40), icon: z.string().max(4), color, defaultProfileId: id.nullable() }).partial(),
    }),
    ({ id: spaceId, patch }) => repo.updateSpace(spaceId, patch),
  );
  handle('spaces.delete', z.object({ id }), ({ id: spaceId }) => {
    for (const tabId of repo.deleteSpace(spaceId)) views.destroy(tabId);
  });

  /* Tabs */
  handle(
    'tabs.open',
    z.object({ providerId: id, profileId: id, spaceId: id, url: httpUrl.optional(), isolated: z.boolean().optional() }),
    (input) => repo.openTab(input),
  );
  handle('tabs.update', z.object({ id, patch: z.object({ keepAlive: z.boolean() }).partial() }), ({ id: tabId, patch }) => {
    const tab = repo.updateTab(tabId, patch);
    d.guard.schedule();
    return tab;
  });
  handle('tabs.move', z.object({ id, spaceId: id, beforeId: id.nullable() }), ({ id: tabId, spaceId, beforeId }) =>
    repo.moveTab(tabId, spaceId, beforeId),
  );
  handle('tabs.close', z.object({ id }), ({ id: tabId }) => {
    views.destroy(tabId);
    repo.closeTab(tabId);
  });
  handle('tabs.reopen', none, () => repo.reopenLastClosed());

  /* Pinned chats */
  handle('pinned.create', z.object({ tabId: id, spaceId: id.nullable() }), ({ tabId, spaceId }) => repo.createPinned(tabId, spaceId));
  handle('pinned.delete', z.object({ id }), ({ id: pinId }) => repo.deletePinned(pinId));
  handle('pinned.touch', z.object({ id }), ({ id: pinId }) => repo.touchPinned(pinId));

  /* Notes, templates, history, drafts */
  handle(
    'notes.save',
    z.object({
      id: id.optional(),
      title: z.string().max(200),
      bodyMd: z.string().max(1_000_000),
      scope: z.enum(['global', 'space', 'provider', 'chat']),
      spaceId: id.nullable().optional(),
      providerId: id.nullable().optional(),
      chatKey: z.string().max(4096).nullable().optional(),
      tags: z.array(z.string().max(40)).max(50).optional(),
    }),
    (input) => repo.saveNote(input),
  );
  handle('notes.delete', z.object({ id }), ({ id: noteId }) => repo.deleteNote(noteId));
  handle(
    'templates.save',
    z.object({
      id: id.optional(),
      title: z.string().min(1).max(120),
      body: z.string().max(200_000),
      tags: z.array(z.string().max(40)).max(50).optional(),
      favorite: z.boolean().optional(),
    }),
    (input) => repo.saveTemplate(input),
  );
  handle('templates.delete', z.object({ id }), ({ id: tplId }) => repo.deleteTemplate(tplId));
  handle('templates.used', z.object({ id }), ({ id: tplId }) => repo.templateUsed(tplId));
  handle(
    'history.add',
    z.object({
      body: z.string().min(1).max(200_000),
      templateId: id.nullable(),
      variables: strMap.nullable(),
      action: z.enum(['staged', 'copied', 'dispatched', 'deep-linked']),
      targets: z.array(dispatchTarget).max(8),
    }),
    (input) => repo.addHistory(input),
  );
  handle('history.list', z.object({ limit: z.number().int().min(1).max(500) }), ({ limit }) => repo.listHistory(limit));
  handle('drafts.get', z.object({ id }), ({ id: draftId }) => repo.getDraft(draftId));
  handle(
    'drafts.save',
    z.object({ id, body: z.string().max(200_000), templateId: id.nullable(), variables: strMap, updatedAt: z.number() }),
    (draft) => repo.saveDraft(draft),
  );
}

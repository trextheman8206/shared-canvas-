import { and, asc, desc, eq, isNotNull, isNull, lt, ne, sql } from 'drizzle-orm';
import { generateKeyBetween } from 'fractional-indexing';
import { ulid } from 'ulid';
import {
  AccError,
  BUILTIN_PROVIDERS,
  DEFAULT_SETTINGS,
  PROFILE_COLORS,
  SEARCH_MARK_CLOSE,
  SEARCH_MARK_OPEN,
  SPACE_COLORS,
  chatKey,
  defaultCapabilities,
  normalizeHttpUrl,
  normalizeOverrides,
  parseVariables,
  type AppSettings,
  type Clip,
  type ClipInput,
  type ClipPatch,
  type DeepPartial,
  type Draft,
  type ExportFileV1,
  type Favorite,
  type FavoriteKind,
  type Folder,
  type HistoryAddInput,
  type ID,
  type ImportResult,
  type Note,
  type NoteInput,
  type PinnedChat,
  type PreflightResult,
  type Profile,
  type PromptHistoryEntry,
  type PromptTemplate,
  type Provider,
  type Platform,
  type ProviderInput,
  type SearchHit,
  type ShortcutConfig,
  type SitePermissionName,
  type Space,
  type Tab,
  type TemplateInput,
} from '@acc/contracts';
import type { Db } from './client';
import * as t from './schema';

const now = () => Date.now();
const DAY = 86_400_000;

function deepMerge<T>(base: T, patch: unknown): T {
  if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) return base;
  const out: Record<string, unknown> = { ...(base as Record<string, unknown>) };
  for (const [k, v] of Object.entries(patch as Record<string, unknown>)) {
    if (v === undefined) continue;
    const cur = out[k];
    out[k] =
      cur !== null && typeof cur === 'object' && !Array.isArray(cur) && v !== null && typeof v === 'object' && !Array.isArray(v)
        ? deepMerge(cur, v)
        : v;
  }
  return out as T;
}

function clampInt(v: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, Math.round(v)));
}

function slugify(s: string): string {
  return (
    s
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 32) || 'provider'
  );
}

/** All persistence goes through here. Main is the only writer. */
export class Repo {
  constructor(private readonly db: Db) {}

  /* ── Seed ──────────────────────────────────────────────────────────── */

  seed(): void {
    this.db.transaction((tx) => {
      // Built-in providers: insert if missing; refresh curated fields, keep user edits (name/color/enabled/override).
      const existing = new Map(tx.select().from(t.providers).all().map((p) => [p.slug, p]));
      let lastKey: string | null = tx.select({ k: t.providers.sortKey }).from(t.providers).orderBy(desc(t.providers.sortKey)).get()?.k ?? null;
      for (const seed of BUILTIN_PROVIDERS) {
        const found = existing.get(seed.slug);
        const ts = now();
        if (found) {
          tx.update(t.providers)
            .set({ homeUrl: seed.homeUrl, origin: new URL(seed.homeUrl).origin, capabilities: seed.capabilities, updatedAt: ts })
            .where(eq(t.providers.id, found.id))
            .run();
        } else {
          lastKey = generateKeyBetween(lastKey, null);
          tx.insert(t.providers)
            .values({
              id: ulid(),
              slug: seed.slug,
              name: seed.name,
              kind: 'builtin',
              homeUrl: seed.homeUrl,
              origin: new URL(seed.homeUrl).origin,
              color: seed.color,
              iconDataUrl: null,
              capabilities: seed.capabilities,
              capabilityOverride: null,
              lastPreflight: null,
              enabled: true,
              sortKey: lastKey,
              createdAt: ts,
              updatedAt: ts,
            })
            .run();
        }
      }

      if (!tx.select({ id: t.profiles.id }).from(t.profiles).get()) {
        const personal = this.insertProfile(tx, 'Personal', PROFILE_COLORS[0] ?? '#7aa2f7', true);
        this.insertProfile(tx, 'Work', PROFILE_COLORS[1] ?? '#9ece6a', false);
        const ts = now();
        tx.insert(t.spaces)
          .values({
            id: ulid(),
            name: 'Home',
            icon: 'H',
            color: SPACE_COLORS[0] ?? '#7aa2f7',
            defaultProfileId: personal.id,
            sortKey: generateKeyBetween(null, null),
            createdAt: ts,
            updatedAt: ts,
          })
          .run();
        for (const tpl of [
          {
            title: 'Explain simply',
            body: 'Explain {{topic}} to someone who is new to it. Keep it under {{words|200}} words and end with one example.',
          },
          {
            title: 'Code review',
            body: 'Review this {{language|TypeScript}} code for bugs, edge cases and readability. List issues by severity.\n\n{{code}}',
          },
          {
            title: 'Compare answers',
            body: 'Here are two answers to the same question. Say which is more accurate and why, then merge the best parts.\n\nQuestion: {{question}}\n\nAnswer A:\n{{answer_a}}\n\nAnswer B:\n{{answer_b}}',
          },
        ]) {
          tx.insert(t.promptTemplates)
            .values({ id: ulid(), title: tpl.title, body: tpl.body, variables: parseVariables(tpl.body), createdAt: ts, updatedAt: ts })
            .run();
        }
      }
    });
  }

  /* ── Settings & UI state ───────────────────────────────────────────── */

  getSetting<T>(key: string): T | null {
    const row = this.db.select().from(t.settings).where(eq(t.settings.key, key)).get();
    return row ? (row.value as T) : null;
  }

  setSetting(key: string, value: unknown): void {
    const ts = now();
    this.db
      .insert(t.settings)
      .values({ key, value, updatedAt: ts })
      .onConflictDoUpdate({ target: t.settings.key, set: { value, updatedAt: ts } })
      .run();
  }

  getAppSettings(): AppSettings {
    // Cloned so callers can modify the result without touching the shared defaults.
    return deepMerge(structuredClone(DEFAULT_SETTINGS), this.getSetting<DeepPartial<AppSettings>>('app') ?? {});
  }

  updateAppSettings(patch: DeepPartial<AppSettings>): AppSettings {
    const next = deepMerge(this.getAppSettings(), patch);
    const h = next.hibernation;
    h.maxLiveViews = clampInt(h.maxLiveViews, 1, 32);
    h.memoryBudgetMB = clampInt(h.memoryBudgetMB, 256, 65_536);
    if (h.idleMinutes !== null) h.idleMinutes = clampInt(h.idleMinutes, 1, 24 * 60);
    next.history.retentionDays = clampInt(next.history.retentionDays, 1, 3650);
    next.history.maxEntries = clampInt(next.history.maxEntries, 50, 100_000);
    next.backup.keepDaily = clampInt(next.backup.keepDaily, 1, 365);
    this.setSetting('app', next);
    return next;
  }

  /** Replaces the shortcut config wholesale; overrides equal to the defaults are dropped. */
  setShortcuts(cfg: ShortcutConfig, platform: Platform): AppSettings {
    const next = this.getAppSettings();
    next.shortcuts = { overrides: normalizeOverrides(platform, cfg.overrides), passthrough: [...new Set(cfg.passthrough)] };
    this.setSetting('app', next);
    return next;
  }

  /* ── Profiles ──────────────────────────────────────────────────────── */

  private insertProfile(db: Pick<Db, 'insert'>, name: string, color: string, isDefault: boolean): Profile {
    const id = ulid();
    const ts = now();
    const row: Profile = { id, name, color, partition: `persist:acc-${id}`, isDefault, createdAt: ts, updatedAt: ts };
    db.insert(t.profiles).values(row).run();
    return row;
  }

  listProfiles(): Profile[] {
    return this.db.select().from(t.profiles).orderBy(asc(t.profiles.createdAt)).all();
  }

  getProfile(id: ID): Profile {
    const p = this.db.select().from(t.profiles).where(eq(t.profiles.id, id)).get();
    if (!p) throw new AccError('NOT_FOUND', 'Profile not found.');
    return p;
  }

  createProfile(name: string, color: string): Profile {
    const clean = name.trim().slice(0, 40);
    if (!clean) throw new AccError('INVALID', 'Give the profile a name.');
    return this.insertProfile(this.db, clean, color, false);
  }

  /** Deletes the profile and (by cascade) its tabs and pinned chats. Caller destroys views and clears storage. */
  deleteProfile(id: ID): Profile {
    const p = this.getProfile(id);
    if (p.isDefault) throw new AccError('PROFILE_DEFAULT', "The default profile can't be deleted.");
    this.db.delete(t.profiles).where(eq(t.profiles.id, id)).run();
    this.pruneFavorites();
    return p;
  }

  /* ── Providers ─────────────────────────────────────────────────────── */

  listProviders(): Provider[] {
    return this.db.select().from(t.providers).orderBy(asc(t.providers.sortKey)).all();
  }

  getProvider(id: ID): Provider {
    const p = this.db.select().from(t.providers).where(eq(t.providers.id, id)).get();
    if (!p) throw new AccError('NOT_FOUND', 'Provider not found.');
    return p;
  }

  saveProvider(input: ProviderInput): Provider {
    const name = input.name.trim().slice(0, 60);
    if (!name) throw new AccError('INVALID', 'Give the provider a name.');
    const homeUrl = normalizeHttpUrl(input.homeUrl);
    if (!homeUrl) throw new AccError('INVALID', 'Enter an http(s) address.');
    const ts = now();

    if (input.id) {
      const cur = this.getProvider(input.id);
      const patch: Partial<typeof t.providers.$inferInsert> = {
        name,
        color: input.color,
        updatedAt: ts,
      };
      if (cur.kind === 'custom') {
        patch.homeUrl = homeUrl;
        patch.origin = new URL(homeUrl).origin;
      }
      if (input.enabled !== undefined) patch.enabled = input.enabled;
      if (input.iconDataUrl !== undefined) patch.iconDataUrl = input.iconDataUrl;
      if (input.capabilityOverride !== undefined) patch.capabilityOverride = input.capabilityOverride;
      this.db.update(t.providers).set(patch).where(eq(t.providers.id, input.id)).run();
      return this.getProvider(input.id);
    }

    const id = ulid();
    const last = this.db.select({ k: t.providers.sortKey }).from(t.providers).orderBy(desc(t.providers.sortKey)).get()?.k ?? null;
    this.db
      .insert(t.providers)
      .values({
        id,
        slug: `custom-${slugify(name)}-${id.slice(-6).toLowerCase()}`,
        name,
        kind: 'custom',
        homeUrl,
        origin: new URL(homeUrl).origin,
        color: input.color,
        iconDataUrl: input.iconDataUrl ?? null,
        capabilities: defaultCapabilities({ authBlockedPatterns: [] }),
        capabilityOverride: input.capabilityOverride ?? null,
        lastPreflight: null,
        enabled: input.enabled ?? true,
        sortKey: generateKeyBetween(last, null),
        createdAt: ts,
        updatedAt: ts,
      })
      .run();
    return this.getProvider(id);
  }

  setPreflight(id: ID, result: PreflightResult): Provider {
    this.db.update(t.providers).set({ lastPreflight: result, updatedAt: now() }).where(eq(t.providers.id, id)).run();
    return this.getProvider(id);
  }

  /** Returns the ids of the provider's tabs that were deleted, so their views can be destroyed. */
  deleteProvider(id: ID, closeTabs: boolean): ID[] {
    const p = this.getProvider(id);
    if (p.kind === 'builtin') throw new AccError('BUILTIN', "Built-in providers can't be deleted. Disable it instead.");
    const tabRows = this.db.select({ id: t.tabs.id, closedAt: t.tabs.closedAt }).from(t.tabs).where(eq(t.tabs.providerId, id)).all();
    if (!closeTabs && tabRows.some((r) => r.closedAt === null)) {
      throw new AccError('HAS_TABS', 'This provider still has open tabs.');
    }
    this.db.transaction((tx) => {
      tx.delete(t.tabs).where(eq(t.tabs.providerId, id)).run();
      tx.delete(t.providers).where(eq(t.providers.id, id)).run();
    });
    this.pruneFavorites();
    return tabRows.map((r) => r.id);
  }

  /* ── Spaces ────────────────────────────────────────────────────────── */

  listSpaces(): Space[] {
    return this.db.select().from(t.spaces).orderBy(asc(t.spaces.sortKey)).all();
  }

  getSpace(id: ID): Space {
    const s = this.db.select().from(t.spaces).where(eq(t.spaces.id, id)).get();
    if (!s) throw new AccError('NOT_FOUND', 'Space not found.');
    return s;
  }

  createSpace(input: { name: string; icon: string; color: string; defaultProfileId: ID | null }): Space {
    const name = input.name.trim().slice(0, 40);
    if (!name) throw new AccError('INVALID', 'Give the space a name.');
    const last = this.db.select({ k: t.spaces.sortKey }).from(t.spaces).orderBy(desc(t.spaces.sortKey)).get()?.k ?? null;
    const ts = now();
    const row: Space = {
      id: ulid(),
      name,
      icon: input.icon.trim().slice(0, 4) || name.slice(0, 1).toUpperCase(),
      color: input.color,
      defaultProfileId: input.defaultProfileId,
      sortKey: generateKeyBetween(last, null),
      createdAt: ts,
      updatedAt: ts,
    };
    this.db.insert(t.spaces).values(row).run();
    return row;
  }

  updateSpace(id: ID, patch: Partial<Pick<Space, 'name' | 'icon' | 'color' | 'defaultProfileId'>>): Space {
    this.getSpace(id);
    this.db.update(t.spaces).set({ ...patch, updatedAt: now() }).where(eq(t.spaces.id, id)).run();
    return this.getSpace(id);
  }

  /** Returns the ids of the space's tabs (deleted by cascade) so their views can be destroyed. */
  deleteSpace(id: ID): ID[] {
    const count = this.db.select({ n: sql<number>`count(*)` }).from(t.spaces).get()?.n ?? 0;
    if (count <= 1) throw new AccError('LAST_SPACE', 'Keep at least one space.');
    const tabIds = this.db.select({ id: t.tabs.id }).from(t.tabs).where(eq(t.tabs.spaceId, id)).all().map((r) => r.id);
    this.db.delete(t.spaces).where(eq(t.spaces.id, id)).run();
    return tabIds;
  }

  /* ── Tabs ──────────────────────────────────────────────────────────── */

  listOpenTabs(): Tab[] {
    return this.db.select().from(t.tabs).where(isNull(t.tabs.closedAt)).orderBy(asc(t.tabs.sortKey)).all();
  }

  getTab(id: ID): Tab {
    const tab = this.db.select().from(t.tabs).where(eq(t.tabs.id, id)).get();
    if (!tab) throw new AccError('NOT_FOUND', 'Tab not found.');
    return tab;
  }

  findTab(id: ID): Tab | null {
    return this.db.select().from(t.tabs).where(eq(t.tabs.id, id)).get() ?? null;
  }

  tabIdsWhere(column: 'profileId' | 'providerId', id: ID): ID[] {
    return this.db
      .select({ id: t.tabs.id })
      .from(t.tabs)
      .where(eq(column === 'profileId' ? t.tabs.profileId : t.tabs.providerId, id))
      .all()
      .map((r) => r.id);
  }

  private lastKeyInSpace(spaceId: ID, excludeId?: ID): string | null {
    const conds = [eq(t.tabs.spaceId, spaceId), isNull(t.tabs.closedAt)];
    if (excludeId) conds.push(ne(t.tabs.id, excludeId));
    return (
      this.db
        .select({ k: t.tabs.sortKey })
        .from(t.tabs)
        .where(and(...conds))
        .orderBy(desc(t.tabs.sortKey))
        .get()?.k ?? null
    );
  }

  openTab(input: { providerId: ID; profileId: ID; spaceId: ID; url?: string; isolated?: boolean }): Tab {
    const provider = this.getProvider(input.providerId);
    this.getProfile(input.profileId);
    this.getSpace(input.spaceId);
    const url = input.url ? normalizeHttpUrl(input.url) : provider.homeUrl;
    if (!url) throw new AccError('INVALID', 'Enter an http(s) address.');
    const ts = now();
    const row: Tab = {
      id: ulid(),
      spaceId: input.spaceId,
      folderId: null,
      providerId: provider.id,
      profileId: input.profileId,
      isolated: input.isolated ?? false,
      url,
      title: provider.name,
      faviconUrl: null,
      pinned: false,
      keepAlive: false,
      zoomFactor: 1,
      snapshotPath: null,
      sortKey: generateKeyBetween(this.lastKeyInSpace(input.spaceId), null),
      lastActiveAt: ts,
      lastVisibleAt: ts,
      closedAt: null,
      createdAt: ts,
      updatedAt: ts,
    };
    this.db.insert(t.tabs).values(row).run();
    return row;
  }

  updateTab(id: ID, patch: Partial<Pick<Tab, 'keepAlive' | 'url' | 'title' | 'faviconUrl' | 'zoomFactor' | 'snapshotPath'>>): Tab {
    this.db.update(t.tabs).set({ ...patch, updatedAt: now() }).where(eq(t.tabs.id, id)).run();
    return this.getTab(id);
  }

  touchTab(id: ID): void {
    const ts = now();
    this.db.update(t.tabs).set({ lastActiveAt: ts, lastVisibleAt: ts }).where(eq(t.tabs.id, id)).run();
  }

  /** Moves a tab into a space and folder (null = loose tabs), before `beforeId` or at the end. */
  moveTab(id: ID, spaceId: ID, folderId: ID | null, beforeId: ID | null): Tab {
    this.getSpace(spaceId);
    if (folderId && this.getFolder(folderId).spaceId !== spaceId) throw new AccError('INVALID', 'That folder is in another space.');
    const siblings = this.db
      .select({ id: t.tabs.id, k: t.tabs.sortKey })
      .from(t.tabs)
      .where(
        and(
          eq(t.tabs.spaceId, spaceId),
          folderId ? eq(t.tabs.folderId, folderId) : isNull(t.tabs.folderId),
          isNull(t.tabs.closedAt),
          ne(t.tabs.id, id),
        ),
      )
      .orderBy(asc(t.tabs.sortKey))
      .all();
    // Loose tabs share the space-wide key sequence with new tabs, so append after the space's last key.
    const key =
      !folderId && !beforeId ? generateKeyBetween(this.lastKeyInSpace(spaceId, id), null) : keyBefore(siblings, beforeId);
    this.db.update(t.tabs).set({ spaceId, folderId, sortKey: key, updatedAt: now() }).where(eq(t.tabs.id, id)).run();
    return this.getTab(id);
  }

  closeTab(id: ID): void {
    this.db.update(t.tabs).set({ closedAt: now(), updatedAt: now() }).where(eq(t.tabs.id, id)).run();
  }

  reopenLastClosed(): Tab | null {
    const last = this.db
      .select()
      .from(t.tabs)
      .where(isNotNull(t.tabs.closedAt))
      .orderBy(desc(t.tabs.closedAt))
      .get();
    if (!last) return null;
    const key = generateKeyBetween(this.lastKeyInSpace(last.spaceId, last.id), null);
    this.db.update(t.tabs).set({ closedAt: null, sortKey: key, updatedAt: now() }).where(eq(t.tabs.id, last.id)).run();
    return this.getTab(last.id);
  }

  clearSnapshotPaths(): void {
    this.db.update(t.tabs).set({ snapshotPath: null }).where(isNotNull(t.tabs.snapshotPath)).run();
  }

  closedTabCount(): number {
    return this.db.select({ n: sql<number>`count(*)` }).from(t.tabs).where(isNotNull(t.tabs.closedAt)).get()?.n ?? 0;
  }

  /** Deletes closed tabs older than maxAgeMs; returns their snapshot paths for cleanup. */
  purgeClosedTabs(maxAgeMs: number): string[] {
    const cutoff = now() - maxAgeMs;
    const rows = this.db
      .select({ id: t.tabs.id, snap: t.tabs.snapshotPath })
      .from(t.tabs)
      .where(and(isNotNull(t.tabs.closedAt), lt(t.tabs.closedAt, cutoff)))
      .all();
    if (rows.length) {
      this.db.delete(t.tabs).where(and(isNotNull(t.tabs.closedAt), lt(t.tabs.closedAt, cutoff))).run();
    }
    return rows.map((r) => r.snap).filter((s): s is string => !!s);
  }

  /* ── Pinned chats ──────────────────────────────────────────────────── */

  listPinned(): PinnedChat[] {
    return this.db.select().from(t.pinnedChats).orderBy(asc(t.pinnedChats.sortKey)).all();
  }

  createPinned(tabId: ID, spaceId: ID | null): PinnedChat {
    const tab = this.getTab(tabId);
    const key = chatKey(tab.url);
    const existing = this.db
      .select()
      .from(t.pinnedChats)
      .where(and(eq(t.pinnedChats.profileId, tab.profileId), eq(t.pinnedChats.chatKey, key)))
      .get();
    if (existing) {
      this.db
        .update(t.pinnedChats)
        .set({ title: tab.title || existing.title, url: tab.url })
        .where(eq(t.pinnedChats.id, existing.id))
        .run();
      return { ...existing, title: tab.title || existing.title, url: tab.url };
    }
    const last = this.db.select({ k: t.pinnedChats.sortKey }).from(t.pinnedChats).orderBy(desc(t.pinnedChats.sortKey)).get()?.k ?? null;
    const row: PinnedChat = {
      id: ulid(),
      providerId: tab.providerId,
      profileId: tab.profileId,
      spaceId,
      url: tab.url,
      chatKey: key,
      title: tab.title || tab.url,
      favorite: false,
      sortKey: generateKeyBetween(last, null),
      createdAt: now(),
      lastOpenedAt: null,
    };
    this.db.insert(t.pinnedChats).values(row).run();
    return row;
  }

  deletePinned(id: ID): void {
    this.db.delete(t.pinnedChats).where(eq(t.pinnedChats.id, id)).run();
    this.pruneFavorites();
  }

  touchPinned(id: ID): void {
    this.db.update(t.pinnedChats).set({ lastOpenedAt: now() }).where(eq(t.pinnedChats.id, id)).run();
  }

  /* ── Notes ─────────────────────────────────────────────────────────── */

  listNotes(): Note[] {
    return this.db.select().from(t.notes).where(eq(t.notes.archived, false)).orderBy(desc(t.notes.updatedAt)).all();
  }

  getNote(id: ID): Note {
    const n = this.db.select().from(t.notes).where(eq(t.notes.id, id)).get();
    if (!n) throw new AccError('NOT_FOUND', 'Note not found.');
    return n;
  }

  saveNote(input: NoteInput): Note {
    const ts = now();
    const fields = {
      title: input.title.slice(0, 200),
      bodyMd: input.bodyMd,
      scope: input.scope,
      spaceId: input.spaceId ?? null,
      providerId: input.providerId ?? null,
      chatKey: input.chatKey ? chatKey(input.chatKey) : null,
      tags: input.tags ?? [],
    };
    if (input.id) {
      this.getNote(input.id);
      this.db.update(t.notes).set({ ...fields, updatedAt: ts }).where(eq(t.notes.id, input.id)).run();
      return this.getNote(input.id);
    }
    const row: Note = { id: ulid(), ...fields, archived: false, createdAt: ts, updatedAt: ts };
    this.db.insert(t.notes).values(row).run();
    return row;
  }

  deleteNote(id: ID): void {
    this.db.delete(t.notes).where(eq(t.notes.id, id)).run();
    this.pruneFavorites();
  }

  /* ── Prompt templates, history, drafts ─────────────────────────────── */

  listTemplates(): PromptTemplate[] {
    return this.db
      .select()
      .from(t.promptTemplates)
      .orderBy(desc(t.promptTemplates.favorite), desc(t.promptTemplates.usageCount), asc(t.promptTemplates.title))
      .all();
  }

  getTemplate(id: ID): PromptTemplate {
    const tpl = this.db.select().from(t.promptTemplates).where(eq(t.promptTemplates.id, id)).get();
    if (!tpl) throw new AccError('NOT_FOUND', 'Template not found.');
    return tpl;
  }

  saveTemplate(input: TemplateInput): PromptTemplate {
    const title = input.title.trim().slice(0, 120);
    if (!title) throw new AccError('INVALID', 'Give the template a title.');
    const ts = now();
    const fields = {
      title,
      body: input.body,
      variables: parseVariables(input.body),
      tags: input.tags ?? [],
      favorite: input.favorite ?? false,
    };
    if (input.id) {
      this.getTemplate(input.id);
      this.db.update(t.promptTemplates).set({ ...fields, updatedAt: ts }).where(eq(t.promptTemplates.id, input.id)).run();
      return this.getTemplate(input.id);
    }
    const row: PromptTemplate = { id: ulid(), ...fields, usageCount: 0, lastUsedAt: null, createdAt: ts, updatedAt: ts };
    this.db.insert(t.promptTemplates).values(row).run();
    return row;
  }

  deleteTemplate(id: ID): void {
    this.db.delete(t.promptTemplates).where(eq(t.promptTemplates.id, id)).run();
    this.pruneFavorites();
  }

  templateUsed(id: ID): void {
    this.db
      .update(t.promptTemplates)
      .set({ usageCount: sql`${t.promptTemplates.usageCount} + 1`, lastUsedAt: now() })
      .where(eq(t.promptTemplates.id, id))
      .run();
  }

  listHistory(limit: number): PromptHistoryEntry[] {
    return this.db.select().from(t.promptHistory).orderBy(desc(t.promptHistory.createdAt)).limit(limit).all();
  }

  /** Logs a prompt. The same body within 60 s merges into the previous entry. */
  addHistory(input: HistoryAddInput): PromptHistoryEntry {
    const ts = now();
    const last = this.db.select().from(t.promptHistory).orderBy(desc(t.promptHistory.createdAt)).get();
    if (last && last.body === input.body && ts - last.createdAt < 60_000) {
      const merged: PromptHistoryEntry = {
        ...last,
        action: input.action,
        targets: input.targets.length ? input.targets : last.targets,
        templateId: input.templateId ?? last.templateId,
        variables: input.variables ?? last.variables,
        createdAt: ts,
      };
      this.db.update(t.promptHistory).set(merged).where(eq(t.promptHistory.id, last.id)).run();
      return merged;
    }
    const row: PromptHistoryEntry = { id: ulid(), ...input, createdAt: ts };
    this.db.insert(t.promptHistory).values(row).run();
    this.pruneHistory();
    return row;
  }

  private pruneHistory(): void {
    const { retentionDays, maxEntries } = this.getAppSettings().history;
    this.db.delete(t.promptHistory).where(lt(t.promptHistory.createdAt, now() - retentionDays * DAY)).run();
    this.db.run(
      sql`DELETE FROM prompt_history WHERE id NOT IN (SELECT id FROM prompt_history ORDER BY created_at DESC LIMIT ${maxEntries})`,
    );
  }

  getDraft(id: ID): Draft | null {
    return this.db.select().from(t.drafts).where(eq(t.drafts.id, id)).get() ?? null;
  }

  saveDraft(d: Draft): void {
    const row = { ...d, updatedAt: now() };
    this.db
      .insert(t.drafts)
      .values(row)
      .onConflictDoUpdate({ target: t.drafts.id, set: { body: row.body, templateId: row.templateId, variables: row.variables, updatedAt: row.updatedAt } })
      .run();
  }

  /* ── Site permissions ──────────────────────────────────────────────── */

  getSitePermission(profileId: ID, origin: string, permission: SitePermissionName): 'allow' | 'deny' | null {
    return (
      this.db
        .select({ d: t.sitePermissions.decision })
        .from(t.sitePermissions)
        .where(
          and(
            eq(t.sitePermissions.profileId, profileId),
            eq(t.sitePermissions.origin, origin),
            eq(t.sitePermissions.permission, permission),
          ),
        )
        .get()?.d ?? null
    );
  }

  setSitePermission(profileId: ID, origin: string, permission: SitePermissionName, decision: 'allow' | 'deny'): void {
    const ts = now();
    this.db
      .insert(t.sitePermissions)
      .values({ id: ulid(), profileId, origin, permission, decision, updatedAt: ts })
      .onConflictDoUpdate({
        target: [t.sitePermissions.profileId, t.sitePermissions.origin, t.sitePermissions.permission],
        set: { decision, updatedAt: ts },
      })
      .run();
  }

  /* ── Folders ───────────────────────────────────────────────────────── */

  listFolders(): Folder[] {
    return this.db.select().from(t.folders).orderBy(asc(t.folders.sortKey)).all();
  }

  getFolder(id: ID): Folder {
    const f = this.db.select().from(t.folders).where(eq(t.folders.id, id)).get();
    if (!f) throw new AccError('NOT_FOUND', 'Folder not found.');
    return f;
  }

  createFolder(spaceId: ID, name: string): Folder {
    this.getSpace(spaceId);
    const last =
      this.db.select({ k: t.folders.sortKey }).from(t.folders).where(eq(t.folders.spaceId, spaceId)).orderBy(desc(t.folders.sortKey)).get()?.k ??
      null;
    const ts = now();
    const row: Folder = {
      id: ulid(),
      spaceId,
      name: name.trim().slice(0, 60) || 'New folder',
      collapsed: false,
      sortKey: generateKeyBetween(last, null),
      createdAt: ts,
      updatedAt: ts,
    };
    this.db.insert(t.folders).values(row).run();
    return row;
  }

  updateFolder(id: ID, patch: Partial<Pick<Folder, 'name' | 'collapsed'>>): Folder {
    this.getFolder(id);
    const set: Partial<Folder> = { updatedAt: now() };
    if (patch.name !== undefined) set.name = patch.name.trim().slice(0, 60) || 'New folder';
    if (patch.collapsed !== undefined) set.collapsed = patch.collapsed;
    this.db.update(t.folders).set(set).where(eq(t.folders.id, id)).run();
    return this.getFolder(id);
  }

  /** Dissolves the folder: its tabs move, in order, to the end of the space's loose tabs. */
  deleteFolder(id: ID): Tab[] {
    const folder = this.getFolder(id);
    const moved: ID[] = [];
    this.db.transaction((tx) => {
      const inside = tx
        .select({ id: t.tabs.id })
        .from(t.tabs)
        .where(and(eq(t.tabs.folderId, id), isNull(t.tabs.closedAt)))
        .orderBy(asc(t.tabs.sortKey))
        .all();
      let key = this.lastKeyInSpace(folder.spaceId);
      for (const row of inside) {
        key = generateKeyBetween(key, null);
        tx.update(t.tabs).set({ folderId: null, sortKey: key, updatedAt: now() }).where(eq(t.tabs.id, row.id)).run();
        moved.push(row.id);
      }
      tx.delete(t.folders).where(eq(t.folders.id, id)).run();
    });
    return moved.map((tabId) => this.getTab(tabId));
  }

  moveFolder(id: ID, beforeId: ID | null): Folder {
    const folder = this.getFolder(id);
    const siblings = this.db
      .select({ id: t.folders.id, k: t.folders.sortKey })
      .from(t.folders)
      .where(and(eq(t.folders.spaceId, folder.spaceId), ne(t.folders.id, id)))
      .orderBy(asc(t.folders.sortKey))
      .all();
    this.db.update(t.folders).set({ sortKey: keyBefore(siblings, beforeId), updatedAt: now() }).where(eq(t.folders.id, id)).run();
    return this.getFolder(id);
  }

  /* ── Favorites ─────────────────────────────────────────────────────── */

  listFavorites(): Favorite[] {
    return this.db.select().from(t.favorites).orderBy(asc(t.favorites.sortKey)).all();
  }

  addFavorite(kind: FavoriteKind, refId: ID, profileId: ID | null): Favorite {
    if (kind === 'session') {
      this.getProvider(refId);
      if (!profileId) throw new AccError('INVALID', 'A session favorite needs a profile.');
      this.getProfile(profileId);
    } else {
      profileId = null;
      if (kind === 'pinned-chat' && !this.db.select({ id: t.pinnedChats.id }).from(t.pinnedChats).where(eq(t.pinnedChats.id, refId)).get()) {
        throw new AccError('NOT_FOUND', 'Pinned chat not found.');
      }
      if (kind === 'prompt') this.getTemplate(refId);
      if (kind === 'note') this.getNote(refId);
    }
    const existing = this.db
      .select()
      .from(t.favorites)
      .where(
        and(
          eq(t.favorites.kind, kind),
          eq(t.favorites.refId, refId),
          profileId ? eq(t.favorites.profileId, profileId) : isNull(t.favorites.profileId),
          isNull(t.favorites.spaceId),
        ),
      )
      .get();
    if (existing) return existing;
    const last = this.db.select({ k: t.favorites.sortKey }).from(t.favorites).orderBy(desc(t.favorites.sortKey)).get()?.k ?? null;
    const row: Favorite = { id: ulid(), kind, refId, profileId, spaceId: null, sortKey: generateKeyBetween(last, null), createdAt: now() };
    this.db.insert(t.favorites).values(row).run();
    return row;
  }

  removeFavorite(id: ID): void {
    this.db.delete(t.favorites).where(eq(t.favorites.id, id)).run();
  }

  moveFavorite(id: ID, beforeId: ID | null): Favorite {
    const fav = this.db.select().from(t.favorites).where(eq(t.favorites.id, id)).get();
    if (!fav) throw new AccError('NOT_FOUND', 'Favorite not found.');
    const siblings = this.db
      .select({ id: t.favorites.id, k: t.favorites.sortKey })
      .from(t.favorites)
      .where(ne(t.favorites.id, id))
      .orderBy(asc(t.favorites.sortKey))
      .all();
    const sortKey = keyBefore(siblings, beforeId);
    this.db.update(t.favorites).set({ sortKey }).where(eq(t.favorites.id, id)).run();
    return { ...fav, sortKey };
  }

  /** Favorites have no foreign keys (they point at several tables), so dangling ones are swept here. */
  pruneFavorites(): void {
    this.db.run(sql`DELETE FROM favorites WHERE
      (kind = 'session' AND (ref_id NOT IN (SELECT id FROM providers) OR profile_id IS NULL OR profile_id NOT IN (SELECT id FROM profiles)))
      OR (kind = 'pinned-chat' AND ref_id NOT IN (SELECT id FROM pinned_chats))
      OR (kind = 'prompt' AND ref_id NOT IN (SELECT id FROM prompt_templates))
      OR (kind = 'note' AND ref_id NOT IN (SELECT id FROM notes))`);
  }

  /* ── Clips ─────────────────────────────────────────────────────────── */

  listClips(limit = 1000): Clip[] {
    return this.db.select().from(t.clips).orderBy(desc(t.clips.createdAt)).limit(limit).all();
  }

  getClip(id: ID): Clip {
    const c = this.db.select().from(t.clips).where(eq(t.clips.id, id)).get();
    if (!c) throw new AccError('NOT_FOUND', 'Clip not found.');
    return c;
  }

  saveClip(input: ClipInput): Clip {
    const bodyText = input.bodyText.replace(/\s+$/, '');
    if (!bodyText.trim()) throw new AccError('INVALID', 'Nothing to save: the selection was empty.');
    const providerId = input.sourceProviderId;
    const profileId = input.sourceProfileId;
    const sourceUrl = input.sourceUrl ? normalizeHttpUrl(input.sourceUrl) : null;
    const ts = now();
    const row: Clip = {
      id: ulid(),
      bodyText,
      bodyMd: input.bodyMd?.trim() ? input.bodyMd : null,
      sourceProviderId:
        providerId && this.db.select({ id: t.providers.id }).from(t.providers).where(eq(t.providers.id, providerId)).get() ? providerId : null,
      sourceProfileId:
        profileId && this.db.select({ id: t.profiles.id }).from(t.profiles).where(eq(t.profiles.id, profileId)).get() ? profileId : null,
      sourceUrl,
      sourceTitle: input.sourceTitle?.slice(0, 300) ?? null,
      chatKey: sourceUrl ? chatKey(sourceUrl) : null,
      captureMethod: input.captureMethod,
      tags: normalizeTags(input.tags ?? []),
      note: input.note?.trim() ? input.note : null,
      favorite: false,
      createdAt: ts,
      updatedAt: ts,
    };
    this.db.insert(t.clips).values(row).run();
    return row;
  }

  updateClip(id: ID, patch: ClipPatch): Clip {
    this.getClip(id);
    const set: Partial<Clip> = { updatedAt: now() };
    if (patch.tags !== undefined) set.tags = normalizeTags(patch.tags);
    if (patch.note !== undefined) set.note = patch.note?.trim() ? patch.note : null;
    if (patch.favorite !== undefined) set.favorite = patch.favorite;
    if (patch.bodyMd !== undefined) set.bodyMd = patch.bodyMd?.trim() ? patch.bodyMd : null;
    this.db.update(t.clips).set(set).where(eq(t.clips.id, id)).run();
    return this.getClip(id);
  }

  deleteClip(id: ID): void {
    this.db.delete(t.clips).where(eq(t.clips.id, id)).run();
  }

  /* ── Search (FTS5) ─────────────────────────────────────────────────── */

  search(query: string, limit = 50): SearchHit[] {
    const terms = query
      .split(/\s+/)
      .map((w) => w.replace(/["*]/g, '').trim())
      .filter(Boolean)
      .slice(0, 12)
      .map((w) => `"${w}"*`);
    if (!terms.length) return [];
    try {
      return this.db.all<SearchHit>(
        sql`SELECT kind, ref_id AS refId, title,
              snippet(search_fts, -1, ${SEARCH_MARK_OPEN}, ${SEARCH_MARK_CLOSE}, '…', 16) AS snippet,
              CASE WHEN kind = 'history' THEN body ELSE NULL END AS body
            FROM search_fts WHERE search_fts MATCH ${terms.join(' ')}
            ORDER BY bm25(search_fts, 5.0, 1.0, 2.0) LIMIT ${limit}`,
      );
    } catch {
      return []; // a query FTS can't parse matches nothing
    }
  }

  /* ── Export / import ───────────────────────────────────────────────── */

  /** Everything the user made. Cookies and site data live in Chromium partitions and are never included. */
  exportData(): ExportFileV1['data'] {
    return {
      profiles: this.listProfiles(),
      providers: this.listProviders(),
      spaces: this.listSpaces(),
      folders: this.listFolders(),
      tabs: this.listOpenTabs().map((tab) => ({ ...tab, snapshotPath: null })),
      pinnedChats: this.listPinned(),
      favorites: this.listFavorites(),
      notes: this.db.select().from(t.notes).orderBy(asc(t.notes.createdAt)).all(),
      promptTemplates: this.listTemplates(),
      promptHistory: this.db.select().from(t.promptHistory).orderBy(asc(t.promptHistory.createdAt)).all(),
      drafts: this.db.select().from(t.drafts).all(),
      clips: this.db.select().from(t.clips).orderBy(asc(t.clips.createdAt)).all(),
      settings: this.getAppSettings(),
    };
  }

  /**
   * Merges an export into this database. Rows are matched by id; an existing row is replaced only
   * when the imported copy is newer. Built-in providers are matched by slug, because each install
   * gives them its own ids. Rows that point at things that don't exist here are skipped.
   * Settings are not imported.
   */
  importData(data: ImportData): ImportResult {
    const res: ImportResult = { added: 0, updated: 0, skipped: 0 };
    this.db.transaction((tx) => {
      const ids = (rows: Array<{ id: ID }>) => new Set(rows.map((r) => r.id));
      const has = (table: AnyTable, id: ID | null | undefined): boolean =>
        !!id && !!tx.select({ id: table.id }).from(table as never).where(eq(table.id, id)).get();

      const upsert = <R extends { id: ID }>(table: AnyTable, rows: R[], stamp: ((r: R) => number) | null, prepare: (r: R) => R | null) => {
        for (const raw of rows) {
          const row = prepare(raw);
          if (!row) {
            res.skipped++;
            continue;
          }
          try {
            const cur = tx.select().from(table as never).where(eq(table.id, row.id)).get() as R | undefined;
            if (!cur) {
              tx.insert(table as never).values(row as never).run();
              res.added++;
            } else if (stamp && stamp(row) > stamp(cur)) {
              tx.update(table as never).set(row as never).where(eq(table.id, row.id)).run();
              res.updated++;
            } else res.skipped++;
          } catch {
            res.skipped++; // e.g. a unique pinned chat that already exists under another id
          }
        }
      };

      // Providers: built-ins map by slug; custom ones import unless their slug is taken.
      const local = tx.select().from(t.providers).all();
      const bySlug = new Map(local.map((p) => [p.slug, p.id]));
      const localIds = ids(local);
      const providerMap = new Map<ID, ID>();
      for (const p of data.providers) {
        const mapped = localIds.has(p.id) ? p.id : bySlug.get(p.slug);
        if (mapped) providerMap.set(p.id, mapped);
      }
      const mapProvider = (id: ID | null) => (id ? (providerMap.get(id) ?? null) : null);

      // Keep exactly one default profile: the local one wins.
      const localProfiles = tx.select({ id: t.profiles.id, isDefault: t.profiles.isDefault }).from(t.profiles).all();
      const localDefault = localProfiles.find((p) => p.isDefault)?.id ?? null;
      const localProfileIds = ids(localProfiles);
      upsert(t.profiles, data.profiles, (r) => r.updatedAt, (r) => ({
        ...r,
        partition: `persist:acc-${r.id}`,
        isDefault: localProfileIds.has(r.id) ? r.id === localDefault : !localDefault && r.isDefault,
      }));

      upsert(t.providers, data.providers.filter((p) => p.kind === 'custom' && !providerMap.has(p.id)), null, (r) => {
        if (bySlug.has(r.slug)) return null;
        providerMap.set(r.id, r.id);
        return { ...r, lastPreflight: null };
      });

      upsert(t.spaces, data.spaces, (r) => r.updatedAt, (r) => ({
        ...r,
        defaultProfileId: has(t.profiles, r.defaultProfileId) ? r.defaultProfileId : null,
      }));
      upsert(t.folders, data.folders, (r) => r.updatedAt, (r) => (has(t.spaces, r.spaceId) ? r : null));
      upsert(t.tabs, data.tabs, (r) => r.updatedAt, (r) => {
        const providerId = mapProvider(r.providerId);
        if (!providerId || !has(t.profiles, r.profileId) || !has(t.spaces, r.spaceId)) return null;
        return { ...r, providerId, folderId: has(t.folders, r.folderId) ? r.folderId : null, snapshotPath: null, closedAt: null };
      });
      upsert(t.pinnedChats, data.pinnedChats, null, (r) => {
        const providerId = mapProvider(r.providerId);
        if (!providerId || !has(t.profiles, r.profileId)) return null;
        return { ...r, providerId, spaceId: has(t.spaces, r.spaceId) ? r.spaceId : null };
      });
      upsert(t.notes, data.notes, (r) => r.updatedAt, (r) => ({
        ...r,
        providerId: mapProvider(r.providerId),
        spaceId: has(t.spaces, r.spaceId) ? r.spaceId : null,
      }));
      upsert(t.promptTemplates, data.promptTemplates, (r) => r.updatedAt, (r) => r);
      upsert(t.promptHistory, data.promptHistory, null, (r) => ({
        ...r,
        templateId: has(t.promptTemplates, r.templateId) ? r.templateId : null,
      }));
      upsert(t.drafts, data.drafts, (r) => r.updatedAt, (r) => r);
      upsert(t.clips, data.clips, (r) => r.updatedAt, (r) => ({
        ...r,
        sourceProviderId: mapProvider(r.sourceProviderId),
        sourceProfileId: has(t.profiles, r.sourceProfileId) ? r.sourceProfileId : null,
      }));
      upsert(t.favorites, data.favorites, null, (r) => {
        const refId = r.kind === 'session' ? mapProvider(r.refId) : r.refId;
        return refId ? { ...r, refId, spaceId: null } : null;
      });
    });
    this.pruneFavorites();
    return res;
  }
}

/* ── Helpers ────────────────────────────────────────────────────────── */

type AnyTable =
  | typeof t.profiles
  | typeof t.providers
  | typeof t.spaces
  | typeof t.folders
  | typeof t.tabs
  | typeof t.pinnedChats
  | typeof t.favorites
  | typeof t.notes
  | typeof t.promptTemplates
  | typeof t.promptHistory
  | typeof t.drafts
  | typeof t.clips;

export type ImportData = Omit<ExportFileV1['data'], 'settings'>;

/** Fractional key that places an item before `beforeId` among ordered siblings, or at the end. */
function keyBefore(siblings: Array<{ id: ID; k: string }>, beforeId: ID | null): string {
  const idx = beforeId ? siblings.findIndex((s) => s.id === beforeId) : -1;
  return idx >= 0
    ? generateKeyBetween(siblings[idx - 1]?.k ?? null, siblings[idx]?.k ?? null)
    : generateKeyBetween(siblings[siblings.length - 1]?.k ?? null, null);
}

export function normalizeTags(tags: string[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const raw of tags) {
    const tag = raw.trim().replace(/^#+/, '').replace(/\s+/g, '-').slice(0, 40);
    if (!tag || seen.has(tag.toLowerCase())) continue;
    seen.add(tag.toLowerCase());
    out.push(tag);
    if (out.length >= 20) break;
  }
  return out;
}

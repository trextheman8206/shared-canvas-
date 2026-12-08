import { and, asc, desc, eq, isNotNull, isNull, lt, ne, sql } from 'drizzle-orm';
import { generateKeyBetween } from 'fractional-indexing';
import { ulid } from 'ulid';
import {
  AccError,
  BUILTIN_PROVIDERS,
  DEFAULT_SETTINGS,
  PROFILE_COLORS,
  SPACE_COLORS,
  chatKey,
  defaultCapabilities,
  normalizeHttpUrl,
  parseVariables,
  type AppSettings,
  type DeepPartial,
  type Draft,
  type HistoryAddInput,
  type ID,
  type Note,
  type NoteInput,
  type PinnedChat,
  type PreflightResult,
  type Profile,
  type PromptHistoryEntry,
  type PromptTemplate,
  type Provider,
  type ProviderInput,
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
    return deepMerge(DEFAULT_SETTINGS, this.getSetting<DeepPartial<AppSettings>>('app') ?? {});
  }

  updateAppSettings(patch: DeepPartial<AppSettings>): AppSettings {
    const next = deepMerge(this.getAppSettings(), patch);
    const h = next.hibernation;
    h.maxLiveViews = clampInt(h.maxLiveViews, 1, 32);
    h.memoryBudgetMB = clampInt(h.memoryBudgetMB, 256, 65_536);
    if (h.idleMinutes !== null) h.idleMinutes = clampInt(h.idleMinutes, 1, 24 * 60);
    next.history.retentionDays = clampInt(next.history.retentionDays, 1, 3650);
    next.history.maxEntries = clampInt(next.history.maxEntries, 50, 100_000);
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

  moveTab(id: ID, spaceId: ID, beforeId: ID | null): Tab {
    this.getSpace(spaceId);
    const siblings = this.db
      .select({ id: t.tabs.id, k: t.tabs.sortKey })
      .from(t.tabs)
      .where(and(eq(t.tabs.spaceId, spaceId), isNull(t.tabs.closedAt), ne(t.tabs.id, id)))
      .orderBy(asc(t.tabs.sortKey))
      .all();
    const idx = beforeId ? siblings.findIndex((s) => s.id === beforeId) : -1;
    const key =
      idx >= 0
        ? generateKeyBetween(siblings[idx - 1]?.k ?? null, siblings[idx]?.k ?? null)
        : generateKeyBetween(siblings[siblings.length - 1]?.k ?? null, null);
    this.db.update(t.tabs).set({ spaceId, sortKey: key, updatedAt: now() }).where(eq(t.tabs.id, id)).run();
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

  /* ── Search (FTS5; UI arrives in Stage 3) ──────────────────────────── */

  search(query: string, limit = 50): Array<{ kind: string; refId: string; snippet: string }> {
    const terms = query
      .split(/\s+/)
      .map((w) => w.replace(/["*]/g, '').trim())
      .filter(Boolean)
      .map((w) => `"${w}"*`);
    if (!terms.length) return [];
    return this.db.all<{ kind: string; refId: string; snippet: string }>(
      sql`SELECT kind, ref_id AS refId, snippet(search_fts, 1, '[', ']', '…', 12) AS snippet
          FROM search_fts WHERE search_fts MATCH ${terms.join(' ')}
          ORDER BY bm25(search_fts, 5.0, 1.0, 2.0) LIMIT ${limit}`,
    );
  }
}

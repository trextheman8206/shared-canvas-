import { DEFAULT_SETTINGS, EXPORT_FORMAT, chatKey, type Clip, type ExportFileV1, type Note, type PromptHistoryEntry, type PromptTemplate } from '@acc/contracts';
import { load, save, type CustomProvider, type Pinned } from './db';
import { BUILTIN_AIS } from './providers';

// Moves data in and out in the desktop app's export format (ai-command-center-export v1), so
// notes, clips and prompts from the desktop app come straight over. Sign-ins never move.

export async function exportAll(): Promise<ExportFileV1> {
  const [notes, clips, templates, history, pinned, custom] = await Promise.all([
    load('notes'),
    load('clips'),
    load('templates'),
    load('history'),
    load('pinned'),
    load('customProviders'),
  ]);
  const now = Date.now();
  return {
    format: EXPORT_FORMAT,
    version: 1,
    exportedAt: now,
    data: {
      profiles: [],
      providers: custom.map((c) => ({
        id: c.id,
        slug: c.slug,
        name: c.name,
        kind: 'custom' as const,
        homeUrl: c.homeUrl,
        origin: new URL(c.homeUrl).origin,
        color: c.color,
        iconDataUrl: null,
        capabilities: {
          embedMode: 'native' as const,
          authRestricted: null,
          authPopupHosts: [],
          authBlockedPatterns: [],
          chatUrlPattern: null,
          promptUrlTemplate: null,
          dispatchMode: 'paste' as const,
          multiSession: true,
        },
        capabilityOverride: null,
        lastPreflight: null,
        enabled: true,
        sortKey: 'a0',
        createdAt: now,
        updatedAt: now,
      })),
      spaces: [],
      folders: [],
      tabs: [],
      pinnedChats: pinned.map((p) => ({
        id: p.id,
        providerId: p.providerId ?? '',
        profileId: '',
        spaceId: null,
        url: p.url,
        chatKey: p.chatKey,
        title: p.title,
        favorite: false,
        sortKey: 'a0',
        createdAt: p.createdAt,
        lastOpenedAt: null,
      })),
      favorites: [],
      notes,
      promptTemplates: templates,
      promptHistory: history,
      drafts: [],
      clips,
      settings: DEFAULT_SETTINGS,
    },
  };
}

export interface ImportCounts {
  added: number;
  updated: number;
  skipped: number;
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const arr = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.filter(isObj) : []);
const str = (v: unknown): string | null => (typeof v === 'string' ? v : null);
const num = (v: unknown, fallback: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);

/** Merges an export into this browser: same id → the newer copy wins; nothing is deleted. */
export async function importAll(raw: unknown): Promise<ImportCounts> {
  if (!isObj(raw) || raw['format'] !== EXPORT_FORMAT || raw['version'] !== 1 || !isObj(raw['data'])) {
    throw new Error("That file isn't an AI Command Center export.");
  }
  const data = raw['data'];
  const counts: ImportCounts = { added: 0, updated: 0, skipped: 0 };

  // Provider ids from the desktop app → ids here (built-ins by slug, custom ones kept).
  const builtinSlugs = new Set(BUILTIN_AIS.map((a) => a.slug));
  const providerMap = new Map<string, string>();
  const custom = await load('customProviders');
  for (const p of arr(data['providers'])) {
    const id = str(p['id']);
    const slug = str(p['slug']);
    const homeUrl = str(p['homeUrl']);
    if (!id || !slug) continue;
    if (p['kind'] === 'builtin' || builtinSlugs.has(slug)) {
      if (builtinSlugs.has(slug)) providerMap.set(id, slug);
      continue;
    }
    if (!homeUrl || !/^https?:\/\//.test(homeUrl)) continue;
    providerMap.set(id, id);
    if (!custom.some((c) => c.id === id)) {
      custom.push({ id, slug, name: str(p['name']) ?? slug, homeUrl, color: str(p['color']) ?? '#7aa2f7' } satisfies CustomProvider);
      counts.added++;
    }
  }
  await save('customProviders', custom);
  const mapProvider = (v: unknown): string | null => {
    const id = str(v);
    return id ? (providerMap.get(id) ?? (builtinSlugs.has(id) ? id : null)) : null;
  };

  const merge = async <T extends { id: string; updatedAt?: number }>(key: 'notes' | 'clips' | 'templates', incoming: T[]) => {
    const current = (await load(key)) as unknown as T[];
    const byId = new Map(current.map((x) => [x.id, x]));
    for (const item of incoming) {
      const have = byId.get(item.id);
      if (!have) {
        byId.set(item.id, item);
        counts.added++;
      } else if ((item.updatedAt ?? 0) > (have.updatedAt ?? 0)) {
        byId.set(item.id, item);
        counts.updated++;
      } else counts.skipped++;
    }
    await save(key, [...byId.values()] as never);
  };

  const notes: Note[] = arr(data['notes']).flatMap((n): Note[] => {
    const id = str(n['id']);
    if (!id) return [];
    const scope = n['scope'] === 'chat' ? 'chat' : 'global';
    return [
      {
        id,
        title: str(n['title']) ?? '',
        bodyMd: str(n['bodyMd']) ?? '',
        scope,
        spaceId: null,
        providerId: mapProvider(n['providerId']),
        chatKey: scope === 'chat' ? str(n['chatKey']) : null,
        tags: Array.isArray(n['tags']) ? (n['tags'] as unknown[]).filter((t): t is string => typeof t === 'string') : [],
        archived: n['archived'] === true,
        createdAt: num(n['createdAt'], Date.now()),
        updatedAt: num(n['updatedAt'], Date.now()),
      },
    ];
  });
  await merge('notes', notes);

  const clips: Clip[] = arr(data['clips']).flatMap((c): Clip[] => {
    const id = str(c['id']);
    const bodyText = str(c['bodyText']);
    if (!id || !bodyText) return [];
    const url = str(c['sourceUrl']);
    return [
      {
        id,
        bodyText,
        bodyMd: str(c['bodyMd']),
        sourceProviderId: mapProvider(c['sourceProviderId']),
        sourceProfileId: null,
        sourceUrl: url,
        sourceTitle: str(c['sourceTitle']),
        chatKey: url ? chatKey(url) : null,
        captureMethod: 'manual',
        tags: Array.isArray(c['tags']) ? (c['tags'] as unknown[]).filter((t): t is string => typeof t === 'string') : [],
        note: str(c['note']),
        favorite: c['favorite'] === true,
        createdAt: num(c['createdAt'], Date.now()),
        updatedAt: num(c['updatedAt'], Date.now()),
      },
    ];
  });
  await merge('clips', clips);

  const templates = arr(data['promptTemplates']).filter((t) => str(t['id']) && str(t['body']) !== null) as unknown as PromptTemplate[];
  await merge('templates', templates);

  const history = await load('history');
  const haveHistory = new Set(history.map((h) => h.id));
  for (const h of arr(data['promptHistory']) as unknown as PromptHistoryEntry[]) {
    if (!h.id || typeof h.body !== 'string' || haveHistory.has(h.id)) continue;
    history.push({ ...h, targets: [] });
    counts.added++;
  }
  history.sort((a, b) => b.createdAt - a.createdAt);
  await save('history', history.slice(0, 200));

  const pinned = await load('pinned');
  const haveKeys = new Set(pinned.map((p) => p.chatKey));
  for (const p of arr(data['pinnedChats'])) {
    const id = str(p['id']);
    const url = str(p['url']);
    if (!id || !url || haveKeys.has(chatKey(url))) continue;
    pinned.push({ id, providerId: mapProvider(p['providerId']), url, chatKey: chatKey(url), title: str(p['title']) ?? url, createdAt: num(p['createdAt'], Date.now()) } satisfies Pinned);
    haveKeys.add(chatKey(url));
    counts.added++;
  }
  await save('pinned', pinned);
  return counts;
}

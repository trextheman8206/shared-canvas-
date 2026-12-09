import type { Clip, Note, PromptHistoryEntry, PromptTemplate } from '@acc/contracts';

// Everything the browser keeps lives in the extension's own local storage on this PC
// (chrome.storage.local with unlimitedStorage). Nothing is sent anywhere.

export interface CustomProvider {
  id: string;
  slug: string;
  name: string;
  homeUrl: string;
  color: string;
}

export interface Pinned {
  id: string;
  providerId: string | null;
  url: string;
  chatKey: string;
  title: string;
  createdAt: number;
}

export interface Settings {
  /** Where the new-tab search box sends words that aren't an address. */
  searchUrl: string;
  /** The composer draft, kept while you switch tabs. */
  draft: { body: string; templateId: string | null; vars: Record<string, string> };
  /** Your Quiet Post address, used instead of Gmail when signing in to sites by email. */
  quietpostEmail: string;
  /** Move finished downloads to your cloud pool (Settings → Cloud pool). */
  cloudDownloads?: boolean;
  /** Let AI tools on this PC (Gemini CLI, Claude Desktop) use this browser (Settings → AI control). */
  aiControl?: boolean;
}

/** One chat in a dataset: the turns as Markdown, ready to export as JSONL for training. */
export interface DatasetItem {
  id: string;
  dataset: string;
  source: string;
  url: string;
  title: string;
  messages: Array<{ role: 'user' | 'assistant'; content: string }>;
  addedAt: number;
}

export interface Stores {
  datasets: DatasetItem[];
  notes: Note[];
  clips: Clip[];
  templates: PromptTemplate[];
  history: PromptHistoryEntry[];
  pinned: Pinned[];
  customProviders: CustomProvider[];
  settings: Settings;
}

export type StoreKey = keyof Stores;

export const DEFAULTS: Stores = {
  datasets: [],
  notes: [],
  clips: [],
  templates: [],
  history: [],
  pinned: [],
  customProviders: [],
  settings: { searchUrl: 'https://www.google.com/search?q=%s', draft: { body: '', templateId: null, vars: {} }, quietpostEmail: '' },
};

export const HISTORY_LIMIT = 200;

export async function load<K extends StoreKey>(key: K): Promise<Stores[K]> {
  const got = await chrome.storage.local.get(key);
  const value = got[key] as Stores[K] | undefined;
  if (value === undefined) return structuredClone(DEFAULTS[key]);
  if (key === 'settings') return { ...DEFAULTS.settings, ...(value as Settings) } as Stores[K];
  return value;
}

export async function save<K extends StoreKey>(key: K, value: Stores[K]): Promise<void> {
  await chrome.storage.local.set({ [key]: value });
}

/** Read, change, write. Pages of this extension share one storage, so changes show everywhere. */
export async function update<K extends StoreKey>(key: K, fn: (current: Stores[K]) => Stores[K]): Promise<Stores[K]> {
  const next = fn(await load(key));
  await save(key, next);
  return next;
}

export function normalizeTags(tags: string[]): string[] {
  const out: string[] = [];
  for (const raw of tags) {
    const t = raw.trim().replace(/^#/, '').toLowerCase().replace(/\s+/g, '-').slice(0, 40);
    if (t && !out.includes(t)) out.push(t);
  }
  return out.slice(0, 20);
}

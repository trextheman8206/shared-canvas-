import { call } from './accounts';
import { isWebUrl } from './providers';

// Several accounts on one site, in the same window and tab. Chromium keeps one set of cookies per
// profile, so switching swaps them: the site's cookies and its pages' local storage are saved for the
// account you leave (encrypted by Windows through the launcher, never in the extension's storage) and
// the saved ones of the account you pick are put back. You sign in to each account yourself, once.

export interface SiteSlot {
  id: string;
  name: string;
}
export interface SiteState {
  active: string | null;
  slots: SiteSlot[];
}
export interface Site {
  key: string;
  label: string;
  /** Cookie domains that belong to it (sign-in pages included). */
  domains: string[];
}

export const SITE_ACCOUNTS_KEY = 'siteAccounts';

// Sites whose sign-in lives on other domains too.
const GROUPS: Site[] = [
  { key: 'google', label: 'Google (Gemini, NotebookLM…)', domains: ['google.com'] },
  { key: 'openai', label: 'ChatGPT', domains: ['chatgpt.com', 'openai.com'] },
  { key: 'microsoft', label: 'Microsoft (Copilot)', domains: ['microsoft.com', 'live.com', 'microsoftonline.com', 'bing.com'] },
  { key: 'anthropic', label: 'Claude', domains: ['claude.ai', 'anthropic.com'] },
];

const isIp = (host: string) => /^[\d.]+$/.test(host) || host.includes(':');

function registrable(host: string): string {
  const parts = host.toLowerCase().replace(/\.$/, '').split('.');
  if (isIp(host) || parts.length <= 2) return host.toLowerCase();
  const tld = parts[parts.length - 1]!;
  const sld = parts[parts.length - 2]!;
  const countrySecondLevel = tld.length === 2 && sld.length <= 3; // co.uk, com.au…
  return parts.slice(countrySecondLevel ? -3 : -2).join('.');
}

export function siteFor(url: string | undefined): Site | null {
  if (!isWebUrl(url)) return null;
  const host = new URL(url).hostname.toLowerCase();
  const reg = registrable(host);
  return GROUPS.find((g) => g.domains.some((d) => reg === d || host === d || host.endsWith(`.${d}`))) ?? { key: reg, label: reg, domains: [reg] };
}

function inSite(url: string | undefined, site: Site): boolean {
  if (!isWebUrl(url)) return false;
  const host = new URL(url).hostname.toLowerCase();
  return site.domains.some((d) => host === d || host.endsWith(`.${d}`));
}

function origins(site: Site): string[] {
  // Servers on this PC (localhost, 127.0.0.1) are plain http; websites get both, sign-in subdomains included.
  return site.domains.flatMap((d) => (isIp(d) || d === 'localhost' ? [`http://${d}/*`] : [`https://${d}/*`, `https://*.${d}/*`, `http://${d}/*`, `http://*.${d}/*`]));
}

/** Reading and changing a site's cookies needs your OK for that site once (call from a click). */
export async function allowSite(site: Site): Promise<boolean> {
  const want = { origins: origins(site) };
  if (await chrome.permissions.contains(want)) return true;
  return chrome.permissions.request(want).catch(() => false);
}

export async function allSites(): Promise<Record<string, SiteState>> {
  const got = (await chrome.storage.local.get(SITE_ACCOUNTS_KEY))[SITE_ACCOUNTS_KEY] as Record<string, SiteState> | undefined;
  return got ?? {};
}

async function saveState(key: string, state: SiteState): Promise<void> {
  const all = await allSites();
  all[key] = state;
  await chrome.storage.local.set({ [SITE_ACCOUNTS_KEY]: all });
}

/* ── Snapshots ─────────────────────────────────────────────────── */

interface Snapshot {
  cookies: chrome.cookies.Cookie[];
  /** origin → that page's local storage */
  storage: Record<string, Record<string, string>>;
}

const MAX_SNAPSHOT = 900_000; // the launcher's replies to Chromium must stay under 1 MB

async function siteCookies(site: Site): Promise<chrome.cookies.Cookie[]> {
  const lists = await Promise.all(site.domains.map((d) => chrome.cookies.getAll({ domain: d })));
  const seen = new Set<string>();
  return lists.flat().filter((c) => {
    const id = `${c.storeId}|${c.domain}|${c.path}|${c.name}`;
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

async function siteTabs(site: Site): Promise<chrome.tabs.Tab[]> {
  return (await chrome.tabs.query({})).filter((t) => t.id !== undefined && inSite(t.url, site));
}

function readLocalStorage(): { origin: string; items: Record<string, string> } {
  const items: Record<string, string> = {};
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      const v = k === null ? null : localStorage.getItem(k);
      if (k !== null && v !== null && v.length <= 65_536) items[k] = v;
    }
  } catch {
    /* storage blocked on this page */
  }
  return { origin: location.origin, items };
}

function writeLocalStorage(items: Record<string, string>): void {
  try {
    localStorage.clear();
    sessionStorage.clear();
    for (const [k, v] of Object.entries(items)) localStorage.setItem(k, v);
  } catch {
    /* storage blocked on this page */
  }
}

async function takeSnapshot(site: Site): Promise<Snapshot> {
  const storage: Snapshot['storage'] = {};
  for (const tab of await siteTabs(site)) {
    const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id! }, func: readLocalStorage }).catch(() => []);
    const got = res?.result as { origin: string; items: Record<string, string> } | undefined;
    if (got && !storage[got.origin]) storage[got.origin] = got.items;
  }
  const snap: Snapshot = { cookies: await siteCookies(site), storage };
  // Keep it under the size limit: drop the biggest stored values first (cookies always stay).
  let size = JSON.stringify(snap).length;
  const entries = Object.entries(storage).flatMap(([o, items]) => Object.entries(items).map(([k, v]) => ({ o, k, n: v.length })));
  entries.sort((a, b) => b.n - a.n);
  for (const e of entries) {
    if (size <= MAX_SNAPSHOT) break;
    delete storage[e.o]![e.k];
    size -= e.n + e.k.length + 6;
  }
  return snap;
}

const cookieUrl = (c: chrome.cookies.Cookie) => `http${c.secure ? 's' : ''}://${c.domain.replace(/^\./, '')}${c.path}`;

async function clearSite(site: Site): Promise<void> {
  for (const c of await siteCookies(site)) await chrome.cookies.remove({ url: cookieUrl(c), name: c.name, storeId: c.storeId }).catch(() => null);
}

async function applySnapshot(site: Site, snap: Snapshot | null): Promise<void> {
  await clearSite(site);
  for (const c of snap?.cookies ?? []) {
    const d: chrome.cookies.SetDetails = { url: cookieUrl(c), name: c.name, value: c.value, path: c.path, secure: c.secure, httpOnly: c.httpOnly, sameSite: c.sameSite, storeId: c.storeId };
    if (!c.hostOnly) d.domain = c.domain;
    if (!c.session && c.expirationDate) d.expirationDate = c.expirationDate;
    await chrome.cookies.set(d).catch(() => null);
  }
  for (const tab of await siteTabs(site)) {
    const items = snap?.storage[new URL(tab.url!).origin] ?? {};
    await chrome.scripting.executeScript({ target: { tabId: tab.id! }, func: writeLocalStorage, args: [items] }).catch(() => null);
  }
}

async function reloadSite(site: Site): Promise<void> {
  for (const tab of await siteTabs(site)) await chrome.tabs.reload(tab.id!).catch(() => null);
}

const slotKey = (site: Site, id: string) => `${site.key}/${id}`;

/** Saves the account you're on (fails loudly rather than lose a sign-in). */
async function saveActive(site: Site, state: SiteState): Promise<string | null> {
  if (!state.active) return null;
  const r = await call({ type: 'session-save', key: slotKey(site, state.active), data: JSON.stringify(await takeSnapshot(site)) });
  return r.ok ? null : `Couldn't save this account's sign-in (${r.error}). Nothing was changed.`;
}

const newId = () => `a${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

/* ── What the panel calls ──────────────────────────────────────── */

export async function siteState(site: Site): Promise<SiteState> {
  return (await allSites())[site.key] ?? { active: null, slots: [] };
}

/** Keeps the account you're signed in to, signs this site out here, and starts a new one. */
export async function addSiteAccount(site: Site, name?: string): Promise<{ error: string | null; name: string; id: string }> {
  const state = await siteState(site);
  if (!state.slots.length) state.slots.push({ id: (state.active = newId()), name: 'Account 1' });
  const error = await saveActive(site, state);
  if (error) return { error, name: '', id: '' };
  let n = state.slots.length + 1;
  while (state.slots.some((s) => s.name === `Account ${n}`)) n++;
  const slot = { id: newId(), name: name?.trim() || `Account ${n}` };
  state.slots.push(slot);
  state.active = slot.id;
  await applySnapshot(site, null);
  await saveState(site.key, state);
  await reloadSite(site);
  return { error: null, name: slot.name, id: slot.id };
}

export async function switchSiteAccount(site: Site, id: string): Promise<string | null> {
  const state = await siteState(site);
  if (state.active === id || !state.slots.some((s) => s.id === id)) return null;
  const error = await saveActive(site, state);
  if (error) return error;
  const r = await call({ type: 'session-load', key: slotKey(site, id) });
  if (!r.ok) return `Couldn't load that account (${r.error}).`;
  let snap: Snapshot | null = null;
  try {
    snap = typeof r['data'] === 'string' ? (JSON.parse(r['data']) as Snapshot) : null;
  } catch {
    snap = null;
  }
  await applySnapshot(site, snap);
  state.active = id;
  await saveState(site.key, state);
  await reloadSite(site);
  return null;
}

export async function renameSiteAccount(site: Site, id: string, name: string): Promise<void> {
  const state = await siteState(site);
  const slot = state.slots.find((s) => s.id === id);
  if (slot && name.trim()) slot.name = name.trim().slice(0, 40);
  await saveState(site.key, state);
}

/** Forgets an account you're not on (its saved sign-in is deleted). */
export async function removeSiteAccount(site: Site, id: string): Promise<string | null> {
  const state = await siteState(site);
  if (state.active === id) return "Switch to another account before removing this one.";
  const r = await call({ type: 'session-delete', key: slotKey(site, id) });
  if (!r.ok) return r.error;
  state.slots = state.slots.filter((s) => s.id !== id);
  if (state.slots.length === 1) {
    // One account left: nothing to switch between any more.
    await call({ type: 'session-delete', key: slotKey(site, state.slots[0]!.id) });
    state.slots = [];
    state.active = null;
  }
  await saveState(site.key, state);
  return null;
}

/** The sign-in this site uses right now, as an account (made "Account 1" if there were none yet). */
export async function ensureCurrentSlot(site: Site): Promise<string> {
  const state = await siteState(site);
  if (state.active) return state.active;
  const id = newId();
  state.slots.push({ id, name: 'Account 1' });
  state.active = id;
  await saveState(site.key, state);
  return id;
}
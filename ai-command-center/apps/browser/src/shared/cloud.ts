import { call } from './accounts';
import { update, type Settings } from './db';

// Your cloud pool (OneDrive, Dropbox, Google Drive, pCloud, Box…), run by the launcher with rclone.
// See launcher/Cloud.cs: biggest account first, files go to the first one with room.

export interface CloudAccount {
  name: string;
  kind: string;
  label: string;
  total: number;
  used: number;
  free: number;
  path?: string;
}
export interface CloudStatus {
  rclone: boolean;
  winfsp: boolean;
  mounted: string | null;
  accounts: CloudAccount[];
}
export interface CloudHit {
  account: string;
  label: string;
  path: string;
  size: number;
  modified: string;
}

export const CLOUD_KINDS: Array<[string, string]> = [
  ['onedrive', 'OneDrive'],
  ['dropbox', 'Dropbox'],
  ['drive', 'Google Drive'],
  ['pcloud', 'pCloud'],
  ['box', 'Box'],
  ['mega', 'Mega'],
];

const CACHE_KEY = 'cloudStatusCache';

export async function cloudStatus(): Promise<CloudStatus | { error: string }> {
  const r = await call({ type: 'cloud-status' });
  if (!r.ok) return { error: r.error };
  const status: CloudStatus = { rclone: !!r['rclone'], winfsp: !!r['winfsp'], mounted: (r['mounted'] as string | null) ?? null, accounts: (r['accounts'] as CloudAccount[]) ?? [] };
  await chrome.storage.local.set({ [CACHE_KEY]: status });
  return status;
}

/** The last status seen (shows at once; sizes take the clouds a few seconds to report). */
export async function cachedCloudStatus(): Promise<CloudStatus | null> {
  return ((await chrome.storage.local.get(CACHE_KEY))[CACHE_KEY] as CloudStatus | undefined) ?? null;
}

/** Each cloud's own website, for its tile. */
export const CLOUD_SITES: Record<string, string> = {
  onedrive: 'https://onedrive.live.com/',
  dropbox: 'https://www.dropbox.com/home',
  drive: 'https://drive.google.com/',
  pcloud: 'https://my.pcloud.com/',
  box: 'https://app.box.com/',
  mega: 'https://mega.nz/fm',
};

/** "OneDrive", "OneDrive 2", "Google Drive (on this PC, G:)"… */
export function cloudName(a: CloudAccount): string {
  if (a.path) return a.label;
  const n = /(\d+)$/.exec(a.name)?.[1];
  return n && n !== '1' ? `${a.label} ${n}` : a.label;
}

/** rclone's sign-in page answers once and then stops; close its leftover tab so it can't confuse. */
async function closeSigninTabs(): Promise<void> {
  for (const t of await chrome.tabs.query({})) {
    if (t.id !== undefined && /^https?:\/\/(localhost|127\.0\.0\.1):53682\//.test(t.url ?? '')) await chrome.tabs.remove(t.id).catch(() => null);
  }
}

/** Opens a sign-in page in a private window, so the site asks which account (it can't reuse the one this
 *  browser is signed in to). Falls back to a normal tab if private windows aren't available. */
export async function openPrivately(url: string): Promise<number | null> {
  try {
    const w = await chrome.windows.create({ url, incognito: true, focused: true });
    return w?.id ?? null;
  } catch {
    await chrome.tabs.create({ url });
    return null;
  }
}

/** Adds a cloud account: its sign-in opens in a private window, then this waits (a few minutes) for the result. */
export async function addCloudAccount(kind: string, label: string, before: number, toast: (m: string) => void, onStatus: (s: CloudStatus) => void): Promise<void> {
  const r = await addCloud(kind);
  if ('error' in r) return toast(r.error);
  const win = await openPrivately(r.url);
  toast(`Sign in to the ${label} account you want to add, in the private window. It asks which account, so pick the new one.`);
  const close = async () => {
    if (win !== null) await chrome.windows.remove(win).catch(() => null);
    await closeSigninTabs();
  };
  for (let tries = 0; tries < 100; tries++) {
    await new Promise((res) => setTimeout(res, 3000));
    const x = await call({ type: 'cloud-add-result', name: r.name });
    const state = x.ok ? String(x['state']) : 'waiting';
    if (state === 'waiting') continue;
    await close();
    const s = await cloudStatus();
    if (!('error' in s)) onStatus(s);
    if (state === 'duplicate') return toast(`That's the same ${label} account you already added, so it wasn't added again. To add another, sign in with a different account.`);
    const why = x.ok && typeof x['message'] === 'string' ? x['message'] : "the sign-in didn't finish";
    if (state === 'failed') return toast(`${label} wasn't added: ${why}`);
    toast(`${label} added to your clouds.`);
    // You asked for downloads to go to the clouds: on with your first account (switch off in Settings).
    if (before === 0 || (before === 1 && !('error' in s) && s.accounts.some((a) => a.path))) await update('settings', (x2): Settings => ({ ...x2, cloudDownloads: true }));
    return;
  }
  toast(`${label} didn't finish. If the sign-in window is still open, finish it there, then press the refresh button.`);
}
/** Adds a Mega account (Mega has no sign-in page for apps: you type its email and password). */
export async function addMega(user: string, pass: string): Promise<string | null> {
  const r = await call({ type: 'cloud-add-mega', user, pass });
  return r.ok ? null : r.error;
}

/** Starts signing in to a new account; returns the page to sign in on (open it in a tab). */
export async function addCloud(kind: string): Promise<{ name: string; url: string } | { error: string }> {
  const r = await call({ type: 'cloud-add', kind });
  return r.ok ? { name: String(r['name']), url: String(r['url']) } : { error: r.error };
}

export async function removeCloud(name: string): Promise<string | null> {
  const r = await call({ type: 'cloud-remove', name });
  return r.ok ? null : r.error;
}

/** Saves text into the pool (under "AI Command Center/"); returns a message for the toast. */
export async function saveToCloud(path: string, text: string): Promise<string> {
  const r = await call({ type: 'cloud-save', path, data: text });
  return r.ok ? `Saved ${path} to ${String(r['account'])}.` : r.error;
}

export async function moveToCloud(file: string): Promise<{ account: string } | { error: string }> {
  const r = await call({ type: 'cloud-move', file });
  return r.ok ? { account: String(r['account']) } : { error: r.error };
}

export async function cloudSearch(q: string): Promise<{ hits: CloudHit[]; error: string | null }> {
  const r = await call({ type: 'cloud-search', q });
  return r.ok ? { hits: (r['results'] as CloudHit[]) ?? [], error: null } : { hits: [], error: r.error };
}

export async function openCloudFile(hit: CloudHit): Promise<string | null> {
  const r = await call({ type: 'cloud-open', account: hit.account, path: hit.path });
  return r.ok ? null : r.error;
}

export async function mountCloud(): Promise<{ letter: string | null } | { error: string }> {
  const r = await call({ type: 'cloud-mount' });
  return r.ok ? { letter: (r['mounted'] as string | null) ?? null } : { error: r.error };
}

export async function unmountCloud(): Promise<void> {
  await call({ type: 'cloud-unmount' });
}

export async function openCloudDrive(): Promise<string | null> {
  const r = await call({ type: 'cloud-open-drive' });
  return r.ok ? null : r.error;
}

export function size(bytes: number): string {
  if (bytes < 0) return '?';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let n = bytes;
  let u = 0;
  while (n >= 1024 && u < units.length - 1) {
    n /= 1024;
    u++;
  }
  return `${n >= 10 || u === 0 ? Math.round(n) : n.toFixed(1)} ${units[u]}`;
}

import { call } from './accounts';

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
];

export async function cloudStatus(): Promise<CloudStatus | { error: string }> {
  const r = await call({ type: 'cloud-status' });
  if (!r.ok) return { error: r.error };
  return { rclone: !!r['rclone'], winfsp: !!r['winfsp'], mounted: (r['mounted'] as string | null) ?? null, accounts: (r['accounts'] as CloudAccount[]) ?? [] };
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

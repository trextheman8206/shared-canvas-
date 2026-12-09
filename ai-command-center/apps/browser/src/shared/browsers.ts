import { call } from './accounts';

// Your other web browsers (found by the launcher): open the page you're on, or a link, in any of them.

export interface OtherBrowser {
  id: string;
  name: string;
}

const CACHE_KEY = 'otherBrowsers';

export async function listBrowsers(): Promise<OtherBrowser[] | null> {
  const r = await call({ type: 'browsers' });
  if (!r.ok) return null;
  const list = (r['browsers'] as OtherBrowser[]) ?? [];
  await chrome.storage.local.set({ [CACHE_KEY]: list });
  return list;
}

export async function cachedBrowsers(): Promise<OtherBrowser[]> {
  return ((await chrome.storage.local.get(CACHE_KEY))[CACHE_KEY] as OtherBrowser[] | undefined) ?? [];
}

/** Opens a browser, with a web page if you give one. Returns an error message, or null. */
export async function openInBrowser(id: string, url?: string): Promise<string | null> {
  const r = await call({ type: 'browser-open', id, ...(url && /^https?:\/\//i.test(url) ? { url } : {}) });
  return r.ok ? null : r.error;
}

/** Popular browsers, with their official download pages (for the ones you don't have). */
export const KNOWN_BROWSERS: Array<{ name: string; match: RegExp; download: string; color: string }> = [
  { name: 'Edge', match: /edge/i, download: 'https://www.microsoft.com/edge/download', color: '#0c8ce9' },
  { name: 'Firefox', match: /firefox/i, download: 'https://www.mozilla.org/firefox/new/', color: '#ff7139' },
  { name: 'Brave', match: /brave/i, download: 'https://brave.com/download/', color: '#fb542b' },
  { name: 'Tor Browser', match: /tor browser/i, download: 'https://www.torproject.org/download/', color: '#7d4698' },
  { name: 'Chrome', match: /google chrome|^chrome$/i, download: 'https://www.google.com/chrome/', color: '#34a853' },
  { name: 'Opera', match: /opera/i, download: 'https://www.opera.com/download', color: '#ff1b2d' },
  { name: 'Vivaldi', match: /vivaldi/i, download: 'https://vivaldi.com/download/', color: '#ef3939' },
];

export function colorOf(name: string): string {
  return KNOWN_BROWSERS.find((k) => k.match.test(name))?.color ?? '#7aa2f7';
}

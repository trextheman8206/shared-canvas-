import { BUILTIN_PROVIDERS, hostOf, normalizeHttpUrl, sameSite } from '@acc/contracts';
import type { CustomProvider } from './db';

// The AI sites the browser knows: the built-in list (shared with the desktop app) plus your own.

export interface Ai {
  /** Built-ins use their slug as id, so it stays the same everywhere. */
  id: string;
  slug: string;
  name: string;
  homeUrl: string;
  color: string;
  builtIn: boolean;
}

const EXTRA: Ai[] = [{ id: 'chatgpt', slug: 'chatgpt', name: 'ChatGPT', homeUrl: 'https://chatgpt.com/', color: '#10a37f', builtIn: true }];

export const BUILTIN_AIS: Ai[] = [
  ...BUILTIN_PROVIDERS.filter((p) => p.slug !== 'chai').map((p) => ({ id: p.slug, slug: p.slug, name: p.name, homeUrl: p.homeUrl, color: p.color, builtIn: true })),
  ...EXTRA,
];

export function allAis(custom: CustomProvider[]): Ai[] {
  return [...BUILTIN_AIS, ...custom.map((c) => ({ ...c, builtIn: false }))];
}

/** The AI a page belongs to: same host first, then same site (so accounts.google.com → Gemini). */
export function aiForUrl(url: string, ais: Ai[]): Ai | null {
  const host = hostOf(url).toLowerCase();
  if (!host) return null;
  return ais.find((a) => hostOf(a.homeUrl).toLowerCase() === host) ?? ais.find((a) => sameSite(url, a.homeUrl)) ?? null;
}

export function isWebUrl(url: string | undefined): url is string {
  return !!url && /^https?:\/\//i.test(url);
}

/** What the new-tab box should open: an address as-is, anything else as a web search. */
export function addressOrSearch(input: string, searchUrl: string): string | null {
  const text = input.trim();
  if (!text) return null;
  const looksLikeAddress = /^[a-z][a-z0-9+.-]*:\/\//i.test(text) || (/^[^\s]+\.[a-z]{2,}(\/\S*)?$/i.test(text) && !text.includes(' ')) || /^localhost(:\d+)?(\/|$)/i.test(text);
  if (looksLikeAddress) {
    const url = normalizeHttpUrl(text);
    if (url) return url;
  }
  return searchUrl.replace('%s', encodeURIComponent(text));
}

export function initials(name: string): string {
  return name.replace(/[^\p{L}\p{N} ]/gu, '').trim().slice(0, 1).toUpperCase() || '?';
}

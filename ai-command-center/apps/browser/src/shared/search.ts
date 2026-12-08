import { SEARCH_MARK_CLOSE, SEARCH_MARK_OPEN } from '@acc/contracts';
import type { Stores } from './db';

export type HitKind = 'note' | 'clip' | 'prompt' | 'history' | 'pinned';

export interface Hit {
  kind: HitKind;
  id: string;
  title: string;
  /** Text around the first match, with SEARCH_MARK_OPEN/CLOSE around each match. */
  snippet: string;
}

function snippet(text: string, words: string[]): string | null {
  const lower = text.toLowerCase();
  const at = words.map((w) => lower.indexOf(w)).filter((i) => i >= 0);
  if (at.length < words.length) return null;
  const first = Math.min(...at);
  const start = Math.max(0, first - 40);
  let cut = text.slice(start, start + 160).replace(/\s+/g, ' ');
  for (const w of words) cut = cut.replace(new RegExp(w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'), (m) => `${SEARCH_MARK_OPEN}${m}${SEARCH_MARK_CLOSE}`);
  return (start > 0 ? '…' : '') + cut + (start + 160 < text.length ? '…' : '');
}

/** Every word must appear (in any order). Newest first within each kind. */
export function searchAll(q: string, s: Pick<Stores, 'notes' | 'clips' | 'templates' | 'history' | 'pinned'>, limit = 60): Hit[] {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  const hits: Hit[] = [];
  const add = (kind: HitKind, id: string, title: string, text: string) => {
    const snip = snippet(`${title}\n${text}`, words);
    if (snip) hits.push({ kind, id, title, snippet: snip });
  };
  for (const n of s.notes) add('note', n.id, n.title || 'Untitled note', n.bodyMd);
  for (const c of s.clips) add('clip', c.id, c.sourceTitle || 'Clip', `${c.bodyText}\n${c.note ?? ''}\n${c.tags.join(' ')}`);
  for (const t of s.templates) add('prompt', t.id, t.title, t.body);
  for (const h of s.history) add('history', h.id, 'Prompt you used', h.body);
  for (const p of s.pinned) add('pinned', p.id, p.title, p.url);
  return hits.slice(0, limit);
}

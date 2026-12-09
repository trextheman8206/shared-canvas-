import { marked } from 'marked';
import { call } from './accounts';
import { saveToCloud } from './cloud';
import type { DatasetItem } from './db';

// A whole dataset as files for NotebookLM or Recall: split into parts of a size that suits the tool,
// as Markdown, plain text or PDF (made by the launcher with this app's own Chromium).

export interface ExportTarget {
  id: 'notebooklm' | 'recall' | 'one';
  name: string;
  /** Words per file we suggest. */
  recommended: number;
  /** The tool's own limit (words), or 0 for none. */
  max: number;
  why: string;
}

export const TARGETS: ExportTarget[] = [
  {
    id: 'notebooklm',
    name: 'NotebookLM',
    recommended: 100_000,
    max: 500_000,
    why: 'NotebookLM takes up to 500,000 words per source and 50 sources per notebook (free plan). Around 100,000 words per file keeps each source focused, so its summaries and citations stay sharp.',
  },
  {
    id: 'recall',
    name: 'Recall',
    recommended: 20_000,
    max: 0,
    why: 'Recall makes one summary card per item and its PDFs can be up to 2,000 pages. Smaller items (about 20,000 words, ~40 pages) give it more useful cards and links between them.',
  },
  { id: 'one', name: 'One file', recommended: 0, max: 0, why: 'Everything in a single file.' },
];

export type ExportFormat = 'pdf' | 'txt' | 'md';

export function wordCount(text: string): number {
  return (text.match(/\S+/g) ?? []).length;
}

export function itemWords(item: DatasetItem): number {
  return item.messages.reduce((n, m) => n + wordCount(m.content), 0);
}

interface Piece {
  item: DatasetItem;
  messages: DatasetItem['messages'];
  continued: boolean;
}

/** Splits chats into parts of at most `perFile` words (0 = one part). Chats stay whole unless one is bigger than a part. */
export function splitDataset(items: DatasetItem[], perFile: number): Piece[][] {
  if (!perFile) return [items.map((item) => ({ item, messages: item.messages, continued: false }))];
  const parts: Piece[][] = [];
  let current: Piece[] = [];
  let words = 0;
  const flush = () => {
    if (current.length) parts.push(current);
    current = [];
    words = 0;
  };
  for (const item of items) {
    const w = itemWords(item);
    if (w > perFile) {
      // A very long chat: its own parts, split between messages.
      flush();
      let chunk: DatasetItem['messages'] = [];
      let n = 0;
      let continued = false;
      for (const m of item.messages) {
        const mw = wordCount(m.content);
        if (chunk.length && n + mw > perFile) {
          parts.push([{ item, messages: chunk, continued }]);
          chunk = [];
          n = 0;
          continued = true;
        }
        chunk.push(m);
        n += mw;
      }
      if (chunk.length) parts.push([{ item, messages: chunk, continued }]);
      continue;
    }
    if (words + w > perFile) flush();
    current.push({ item, messages: item.messages, continued: false });
    words += w;
  }
  flush();
  return parts;
}

function speaker(role: string, source: string): string {
  return role === 'user' ? 'You' : source || 'AI';
}

export function partMarkdown(dataset: string, part: Piece[], index: number, total: number): string {
  const head = total > 1 ? `# ${dataset} (part ${index + 1} of ${total})` : `# ${dataset}`;
  const chats = part.map(({ item, messages, continued }) => {
    const title = `## ${item.title || item.url}${continued ? ' (continued)' : ''}`;
    const meta = `*${item.source} · ${new Date(item.addedAt).toLocaleDateString()}${item.url ? ` · ${item.url}` : ''}*`;
    const body = messages.map((m) => `**${speaker(m.role, item.source)}:**\n\n${m.content.trim()}`).join('\n\n');
    return `${title}\n\n${meta}\n\n${body}`;
  });
  return `${head}\n\n${chats.join('\n\n---\n\n')}\n`;
}

/** Plain text: the Markdown without its markup, code kept as-is. */
export function markdownToText(md: string): string {
  return md
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/(^|[^*])\*(?!\s)(.+?)\*/g, '$1$2')
    .replace(/^---$/gm, '────────────────────────');
}

const PDF_CSS = `body{font:11pt/1.5 "Segoe UI",system-ui,sans-serif;color:#111;margin:0}
h1{font-size:20pt;margin:0 0 12pt}h2{font-size:14pt;margin:18pt 0 4pt;page-break-after:avoid}
em{color:#555}pre{background:#f4f4f6;border:1px solid #ddd;border-radius:4px;padding:8pt;white-space:pre-wrap;word-break:break-word;font:9pt/1.4 Consolas,"Cascadia Code",monospace}
code{font-family:Consolas,"Cascadia Code",monospace;font-size:9.5pt}hr{border:0;border-top:1px solid #ccc;margin:16pt 0}
table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:3pt 6pt}img{max-width:100%}
@page{margin:16mm 15mm}`;

export function markdownToHtml(md: string, title: string): string {
  const body = marked.parse(md, { async: false, gfm: true }) as string;
  const esc = title.replace(/[<&>]/g, (c) => ({ '<': '&lt;', '&': '&amp;', '>': '&gt;' })[c]!);
  return `<!doctype html><html><head><meta charset="utf-8"><title>${esc}</title><style>${PDF_CSS}</style></head><body>${body}</body></html>`;
}

function fileName(dataset: string, target: ExportTarget, index: number, total: number, ext: string): string {
  const base = `${dataset}${target.id === 'one' ? '' : ` for ${target.name}`}`;
  return `${base}${total > 1 ? ` (part ${index + 1} of ${total})` : ''}.${ext}`;
}

/** Makes the files and puts them in Downloads or in your clouds; returns what happened. */
export async function exportDataset(
  dataset: string,
  items: DatasetItem[],
  target: ExportTarget,
  perFile: number,
  format: ExportFormat,
  dest: 'downloads' | 'cloud',
  progress: (m: string) => void,
): Promise<string> {
  const parts = splitDataset(items, target.id === 'one' ? 0 : perFile);
  let done = 0;
  let where = '';
  for (let i = 0; i < parts.length; i++) {
    progress(`Making file ${i + 1} of ${parts.length}…`);
    const md = partMarkdown(dataset, parts[i]!, i, parts.length);
    const name = fileName(dataset, target, i, parts.length, format);
    if (format === 'pdf') {
      const r = await call({ type: 'make-pdf', html: markdownToHtml(md, name), name: name.replace(/\.pdf$/, ''), dest, folder: `Exports/${dataset}` });
      if (!r.ok) return `Stopped at file ${i + 1}: ${r.error}`;
      where = String(r['where']);
    } else {
      const text = format === 'txt' ? markdownToText(md) : md;
      if (dest === 'cloud') {
        const msg = await saveToCloud(`Exports/${dataset}/${name}`, text);
        if (!msg.startsWith('Saved')) return `Stopped at file ${i + 1}: ${msg}`;
        where = msg.replace(/^Saved .* to /, '').replace(/\.$/, '');
      } else {
        const url = URL.createObjectURL(new Blob([text], { type: format === 'md' ? 'text/markdown' : 'text/plain' }));
        await chrome.downloads.download({ url, filename: name, conflictAction: 'uniquify' });
        setTimeout(() => URL.revokeObjectURL(url), 60_000);
        where = 'your Downloads folder';
      }
    }
    done++;
  }
  const kind = format.toUpperCase();
  return `Made ${done} ${kind} file${done === 1 ? '' : 's'} for ${target.name}, saved to ${dest === 'downloads' && format === 'pdf' ? 'your Downloads folder' : where}.`;
}
